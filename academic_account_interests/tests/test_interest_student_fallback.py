##############################################################################
# For copyright and license notices, see __manifest__.py file in module root
# directory
##############################################################################
from dateutil.relativedelta import relativedelta
from odoo import Command, fields
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestInterestStudentFallback(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        Partner = cls.env["res.partner"]

        cls.sale_journal = cls.env["account.journal"].search(
            [("type", "=", "sale"), ("company_id", "=", cls.company.id)], limit=1
        )
        cls.income_account = cls.env["account.account"].search(
            [("account_type", "=", "income"), ("company_ids", "in", [cls.company.id])], limit=1
        )
        cls.receivable_accounts = cls.env["account.account"].search(
            [("account_type", "=", "asset_receivable"), ("company_ids", "in", [cls.company.id])]
        )

        cls.interest_product = cls.env["product.product"].create({"name": "Interest 70280", "type": "service"})
        cls.interest = cls.env["res.company.interest"].create(
            {
                "company_id": cls.company.id,
                "receivable_account_ids": [(6, 0, cls.receivable_accounts.ids)],
                "interest_product_id": cls.interest_product.id,
                "rate": 0.08,
                "rule_type": "monthly",
                "interval": 1,
            }
        )

        cls.customer = Partner.create({"name": "Customer 70280"})
        cls.family = Partner.create({"name": "Family 70280", "partner_type": "family"})
        cls.student = Partner.create({"name": "Student 70280", "partner_type": "student", "parent_id": cls.family.id})

        cls.from_date = fields.Date.today()
        cls.to_date = cls.from_date + relativedelta(months=1)
        cls.overdue_date = cls.from_date - relativedelta(days=60)

    def _create_overdue_invoice(self, partner, student=None):
        vals = {
            "move_type": "out_invoice",
            "partner_id": partner.id,
            "journal_id": self.sale_journal.id,
            "invoice_date": self.overdue_date,
            "invoice_date_due": self.overdue_date,
            "invoice_line_ids": [
                (
                    0,
                    0,
                    {
                        "name": "Line 70280",
                        "quantity": 1,
                        "price_unit": 100.0,
                        "account_id": self.income_account.id,
                    },
                )
            ],
        }
        if student:
            vals["student_id"] = student.id
        move = self.env["account.move"].create(vals)
        move.action_post()
        return move

    def test_debt_included_when_no_student(self):
        move = self._create_overdue_invoice(self.customer)
        self.assertFalse(move.student_id)

        deuda = self.interest.with_company(self.company)._calculate_debts(self.from_date, self.to_date)

        self.assertIn(self.customer, deuda)
        self.assertGreater(deuda[self.customer]["values"].get("Deuda periodos anteriores", 0), 0)
        self.assertEqual(deuda[self.customer]["values"].get("partner_id"), self.customer)

    def test_debt_grouped_by_student_when_present(self):
        move = self._create_overdue_invoice(self.family, student=self.student)
        self.assertEqual(move.student_id, self.student)

        deuda = self.interest.with_company(self.company)._calculate_debts(self.from_date, self.to_date)

        self.assertIn(self.student, deuda)
        self.assertNotIn(self.family, deuda)
        self.assertEqual(deuda[self.student]["values"].get("partner_id"), self.family)

    def test_last_period_installments_in_foreign_currency(self):
        # 1000 at 2 units per company currency unit, in two installments: only 250 is due in the period
        currency = self.env["res.currency"].create(
            {
                "name": "Q70",
                "symbol": "Q",
                "rate_ids": [
                    Command.create({"name": self.overdue_date, "rate": 2.0, "company_id": self.company.root_id.id})
                ],
            }
        )
        term = self.env["account.payment.term"].create(
            {
                "name": "Two installments",
                "line_ids": [
                    Command.create({"value": "percent", "value_amount": 50, "nb_days": 0}),
                    Command.create({"value": "percent", "value_amount": 50, "nb_days": 60}),
                ],
            }
        )
        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.family.id,
                "student_id": self.student.id,
                "journal_id": self.sale_journal.id,
                "currency_id": currency.id,
                "invoice_date": self.from_date,
                "invoice_payment_term_id": term.id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Line",
                            "price_unit": 1000.0,
                            "account_id": self.income_account.id,
                            "tax_ids": [Command.clear()],
                        }
                    )
                ],
            }
        )
        move.action_post()

        debt = self.interest.with_company(self.company)._calculate_debts(self.from_date, self.to_date)

        days = (self.to_date - self.from_date).days
        self.assertAlmostEqual(debt[self.student]["values"]["Deuda último periodo"], 250 * days * 0.08 / 30)

    def test_late_payments_only_cover_the_company_of_the_rule(self):
        branch = self.env["res.company"].create({"name": "Branch 70280", "parent_id": self.company.id})
        self.env.cr.precommit.run()  # load the chart of accounts of the branch
        self.env.user.company_ids |= branch
        journal = self.env["account.journal"].create(
            {"name": "Branch entries", "code": "BR702", "type": "general", "company_id": branch.id}
        )
        receivable = self.receivable_accounts[:1]
        due_date = self.from_date + relativedelta(days=5)
        moves = self.env["account.move"].create(
            [
                {
                    "journal_id": journal.id,
                    "company_id": branch.id,
                    "date": date,
                    "line_ids": [
                        Command.create(
                            {
                                "account_id": receivable.id,
                                "partner_id": self.customer.id,
                                "balance": sign * 100.0,
                                "date_maturity": due_date,
                            }
                        ),
                        Command.create({"account_id": self.income_account.id, "balance": -sign * 100.0}),
                    ],
                }
                for date, sign in ((self.from_date, 1), (due_date + relativedelta(days=10), -1))
            ]
        )
        moves.action_post()
        moves.line_ids.filtered(lambda line: line.account_id == receivable).reconcile()
        branch_rule = self.interest.copy({"company_id": branch.id})
        (self.interest | branch_rule).late_payment_interest = True

        debt = self.interest.with_company(self.company)._calculate_debts(self.from_date, self.to_date)
        self.assertNotIn(self.customer, debt)
        debt = branch_rule.with_company(branch)._calculate_debts(self.from_date, self.to_date)
        self.assertAlmostEqual(debt[self.customer]["values"]["Deuda pagos vencidos"], 100 * 10 * 0.08 / 30)
