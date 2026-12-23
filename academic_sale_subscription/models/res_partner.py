##############################################################################
# For copyright and license notices, see __manifest__.py file in module root
# directory
##############################################################################
import copy
import logging
from collections import defaultdict

from markupsafe import Markup, escape
from odoo import api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class ResPartner(models.Model):
    _inherit = "res.partner"

    current_subscription_ids = fields.One2many(
        "sale.order.line",
        compute="_compute_current_subscription",
    )

    def _compute_current_subscription(self):
        for rec in self:
            # a partner still being filled in a form has no id to search against
            if not rec._origin.id:
                rec.current_subscription_ids = False
                continue
            rec.current_subscription_ids = (
                self.env["sale.order.line"]
                .search([("order_partner_id", "=", rec._origin.id), ("order_id.subscription_state", "=", "3_progress")])
                .filtered(
                    lambda line: not line.order_id.end_date
                    or (line.order_id.next_invoice_date and line.order_id.next_invoice_date < line.order_id.end_date)
                )
            )

    def _has_pending_debt(self):
        self.ensure_one()
        if self.partner_type != "student":
            return False

        payment_responsible = self.payment_responsible_ids
        if not payment_responsible:
            return False

        unpaid_invoices = self.env["account.move"].search(
            [
                ("partner_id", "in", payment_responsible.ids),
                ("move_type", "in", ["out_invoice", "out_refund"]),
                ("state", "=", "posted"),
                ("payment_state", "in", ["not_paid", "partial"]),
            ],
            limit=1,
        )
        return bool(unpaid_invoices)

    def _get_students_with_debt(self):
        students = self.filtered(lambda r: r.partner_type == "student")
        if not students:
            return self.env["res.partner"]

        all_responsible_ids = students.mapped("payment_responsible_ids").ids
        if not all_responsible_ids:
            return self.env["res.partner"]

        unpaid_invoices = self.env["account.move"].search(
            [
                ("partner_id", "in", all_responsible_ids),
                ("move_type", "in", ["out_invoice", "out_refund"]),
                ("state", "=", "posted"),
                ("payment_state", "in", ["not_paid", "partial"]),
            ],
        )
        responsible_with_debt = unpaid_invoices.mapped("partner_id")
        return students.filtered(lambda s: s.payment_responsible_ids & responsible_with_debt)

    @api.model
    def _cron_send_grouped_invoice_notice(self):
        for company in self.env["res.company"].search([("academic_grouped_invoice_notice", "=", True)]):
            self.with_company(company)._send_grouped_invoice_notice()

    @api.model
    def _get_grouped_invoice_notice_domain(self):
        company = self.env.company
        return [
            ("company_id", "=", company.id),
            ("move_type", "=", "out_invoice"),
            ("state", "=", "posted"),
            ("is_move_sent", "=", False),
            ("student_id", "!=", False),
            ("payment_state", "in", ["not_paid", "partial"]),
            ("invoice_date", ">=", company.academic_grouped_invoice_notice_date_from),
        ]

    @api.model
    def _get_grouped_invoice_notice_batch_size(self):
        """Invoices per run. Every one of them renders a pdf, so the first run of a school with history
        behind it would otherwise generate them all in a single transaction."""
        return int(
            self.env["ir.config_parameter"]
            .sudo()
            .get_param("academic_sale_subscription.grouped_invoice_notice_batch_size", 200)
        )

    def _get_grouped_invoice_notice_moves(self):
        """Invoices of this notice. The mail template only displays what this method returns."""
        self.ensure_one()
        return self.env["account.move"].browse(self.env.context.get("grouped_invoice_notice_move_ids", []))

    def _get_grouped_invoice_notice_total_due(self):
        """What the students of this responsible still owe, including what is not in this notice. Invoices are
        billed to a single responsible, but every responsible of a student sees the whole debt."""
        self.ensure_one()
        moves = self.env["account.move"].search(
            [
                ("company_id", "=", self.env.company.id),
                ("student_id.payment_responsible_ids", "in", self.ids),
                ("move_type", "in", ["out_invoice", "out_refund"]),
                ("state", "=", "posted"),
                ("payment_state", "in", ["not_paid", "partial"]),
            ]
        )
        return sum(moves.mapped("amount_residual_signed"))

    @api.model
    def _post_grouped_invoice_notice_warnings(self, bodies_by_move):
        """The invoice stays unsent, so the cron takes it again every day: only the first run notes it."""
        for move, body in bodies_by_move.items():
            if move.grouped_invoice_notice_warned:
                continue
            move.message_post(body=body, subtype_xmlid="mail.mt_note")
            move.grouped_invoice_notice_warned = True

    @api.model
    def _group_invoice_notice_moves(self, moves):
        """Split the invoices into the ones each responsible gets and the ones nobody can be mailed for."""
        moves_by_responsible = defaultdict(lambda: self.env["account.move"])
        orphan_moves = self.env["account.move"]
        for move in moves:
            if not move.student_id.payment_responsible_ids:
                orphan_moves |= move
                continue
            for responsible in move.student_id.payment_responsible_ids:
                moves_by_responsible[responsible] |= move
        # A student with no payment responsible used to be mailed to the invoice partner: say it out loud
        self._post_grouped_invoice_notice_warnings(
            {
                move: self.env._(
                    "The grouped invoice notice was not sent: %s has no payment responsible.",
                    move.student_id.display_name,
                )
                for move in orphan_moves
            }
        )

        unreachable_by_move = defaultdict(lambda: self.env["res.partner"])
        for responsible in [responsible for responsible in moves_by_responsible if not responsible.email]:
            for move in moves_by_responsible.pop(responsible):
                unreachable_by_move[move] |= responsible
        # An invoice another responsible does get is not unsent: only note the ones nobody can be mailed for
        reachable_moves = self.env["account.move"].union(*moves_by_responsible.values())
        self._post_grouped_invoice_notice_warnings(
            {
                move: self.env._(
                    "The grouped invoice notice was not sent: %s has no email address.",
                    ", ".join(responsibles.mapped("display_name")),
                )
                for move, responsibles in unreachable_by_move.items()
                if move not in reachable_moves
            }
        )
        return moves_by_responsible

    @api.model
    def _group_invoice_notice_families(self, moves_by_responsible):
        """The responsibles tied together by a shared invoice, with the invoices of the whole group."""
        families = []
        for responsible, moves in moves_by_responsible.items():
            family, family_moves, apart = [responsible], moves, []
            for other_family, other_moves in families:
                if other_moves & family_moves:
                    family, family_moves = family + other_family, family_moves | other_moves
                else:
                    apart.append((other_family, other_moves))
            families = apart + [(family, family_moves)]
        return families

    @api.model
    def _take_grouped_invoice_notice_batch(self, moves_by_responsible):
        """Whole families up to the batch size, so nobody gets their notice split in two days. Cutting
        between two responsibles of the same student would leave the second one with the invoices already
        marked as sent, and the first run would be the only notice they ever get."""
        batch_size = self._get_grouped_invoice_notice_batch_size()
        batch = {}
        taken = 0
        for family, family_moves in self._group_invoice_notice_families(moves_by_responsible):
            if taken and taken + len(family_moves) > batch_size:
                break
            for responsible in family:
                batch[responsible] = moves_by_responsible[responsible]
            taken += len(family_moves)
        return batch

    @api.model
    def _send_grouped_invoice_notice(self):
        company = self.env.company
        template = company.academic_grouped_invoice_notice_template_id
        if not template:
            _logger.warning("No grouped invoice notice template set on company %s, skipping it.", company.display_name)
            return
        if not company.academic_grouped_invoice_notice_date_from:
            # the domain filters by it: an empty date would quietly leave every invoice out
            _logger.warning("No grouped invoice notice date set on company %s, skipping it.", company.display_name)
            return
        moves = self.env["account.move"].search(self._get_grouped_invoice_notice_domain())
        if not moves:
            return

        moves_by_responsible = self._group_invoice_notice_moves(moves)
        if not moves_by_responsible:
            return
        batch = self._take_grouped_invoice_notice_batch(moves_by_responsible)
        responsibles_left = len(moves_by_responsible) - len(batch)

        # The legal PDF comes from Odoo's own sending mechanism; the manual method generates and links it
        # without mailing one invoice at a time. One call for every invoice going out, because Odoo renders
        # the pdfs in batches and a call per responsible would render a batch for each of them.
        to_notice = self.env["account.move"].union(*batch.values())
        self.env["account.move.send"]._generate_and_send_invoices(
            to_notice, allow_raising=False, allow_fallback_pdf=True, sending_methods={"manual"}
        )
        # The proforma fallback is never linked to the move, so those invoices would go out with no pdf
        without_pdf = to_notice.filtered(lambda move: not move.invoice_pdf_report_id)
        if without_pdf:
            self._post_grouped_invoice_notice_warnings(
                {
                    move: self.env._("The grouped invoice notice was not sent: the invoice pdf could not be generated.")
                    for move in without_pdf
                }
            )
            for responsible in list(batch):
                batch[responsible] -= without_pdf
                if not batch[responsible]:
                    del batch[responsible]

        sent_moves = failed_moves = self.env["account.move"]
        for responsible, responsible_moves in batch.items():
            # One responsible failing would otherwise roll back every notice of the run
            try:
                with self.env.cr.savepoint():
                    responsible._send_grouped_invoice_notice_mail(template, responsible_moves)
            except Exception:
                self.env.invalidate_all()
                _logger.exception("Could not send the grouped invoice notice to partner %s.", responsible.id)
                failed_moves |= responsible_moves
            else:
                sent_moves |= responsible_moves

        # Odoo marks the invoice when it renders the pdf, before the savepoint, so a notice that failed
        # would leave it sent with no mail behind it. One another responsible did get stays sent: retrying
        # it every day would mail them the same notice over and over.
        if unsent_moves := failed_moves - sent_moves:
            unsent_moves.is_move_sent = False
            self._post_grouped_invoice_notice_warnings(
                {
                    move: self.env._("The grouped invoice notice could not be sent: the next run retries it.")
                    for move in unsent_moves
                }
            )

        # Only if this run sent something: otherwise a failure that repeats would retrigger the cron forever
        if responsibles_left and sent_moves:
            self.env.ref("academic_sale_subscription.ir_cron_grouped_invoice_notice").sudo()._trigger()

    def _send_grouped_invoice_notice_mail(self, template, moves):
        self.ensure_one()
        # A copy of each pdf, so that deleting the notice mail never reaches the invoice attachment
        attachments = self.env["ir.attachment"].create(
            [
                {"name": attachment.name, "raw": attachment.raw, "mimetype": attachment.mimetype}
                # One at a time: the hook is written for a single invoice, and a localization override
                # reading a simple field on several of them would break the whole notice
                for move in moves
                for attachment in self.env["account.move.send"]._get_invoice_extra_attachments(move)
            ]
        )
        template.with_context(grouped_invoice_notice_move_ids=moves.ids).send_mail(
            self.id, email_values={"attachment_ids": attachments.ids}
        )
        # Odoo only marks the move when it creates the pdf, so a move that already had one would be noticed again
        moves.is_move_sent = True
        body = self.env._("Grouped invoice notice sent to %s.", self.display_name)
        for move in moves:
            move.message_post(body=body, subtype_xmlid="mail.mt_note")

    def action_archive(self):
        if not self.env.context.get("skip_debt_check"):
            families = self.filtered(lambda p: p.partner_type == "family" and p.active)
            families_with_debt = families.filtered(lambda f: f.student_ids._get_students_with_debt())
            if families_with_debt:
                return {
                    "type": "ir.actions.act_window",
                    "res_model": "archive.family.debt.wizard",
                    "views": [(False, "form")],
                    "view_mode": "form",
                    "target": "new",
                    "context": {"default_family_ids": [(6, 0, self.ids)]},
                }
        return super().action_archive()

    def open_academic_order_wizard(self):
        action = self.env["ir.actions.actions"]._for_xml_id(
            "academic_sale_subscription.action_view_academic_order_wizard"
        )
        if academic_group := self.env.context.get("academic_group_id"):
            action.update(
                {
                    "context": {"academic_group_id": academic_group},
                }
            )
        return action

    def action_generate_debt_free_certificate(self):
        students = self.filtered(lambda r: r.partner_type == "student")

        if not students:
            return False

        students_with_debt = students._get_students_with_debt()

        if students_with_debt:
            raise UserError(
                self.env._(
                    "The payment responsible of the following students have pending debt and certificates cannot be generated:"
                )
                + "\n - "
                + "\n - ".join(students_with_debt.mapped("name"))
            )

        students_no_debt = students - students_with_debt

        if len(students_no_debt) == 1:
            return self.env.ref("academic_sale_subscription.report_debt_free_certificate").report_action(
                students_no_debt
            )

        # For multiple students, use academic_do_multi_print
        report = self.env.ref("academic_sale_subscription.report_debt_free_certificate")
        report_actions = [report.report_action(student, config=False) for student in students_no_debt]

        return {
            "type": "ir.actions.client",
            "tag": "academic_do_multi_print",
            "params": {
                "reports": report_actions,
            },
        }

    def action_send_debt_free_certificate_email(self):
        students = self.filtered(lambda r: r.partner_type == "student")
        students_with_debt = students._get_students_with_debt()
        students_no_debt = students - students_with_debt

        if students_with_debt:
            raise UserError(
                self.env._(
                    "The payment responsible of the following students have pending debt and certificates cannot be sent:"
                )
                + "\n - "
                + "\n - ".join(students_with_debt.mapped("name"))
            )

        if students_no_debt:
            template = self.env.ref("academic_sale_subscription.email_template_debt_free_certificate")
            for student in students_no_debt:
                if student.payment_responsible_ids:
                    template.send_mail(student.id, force_send=True)

            if len(students_no_debt) == 1:
                message = self.env._("Certificate sent successfully to payment responsible.")
            else:
                message = self.env._("%s certificates sent successfully.") % len(students_no_debt)

            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": self.env._("Certificates Sent"),
                    "message": message,
                    "type": "success",
                    "sticky": False,
                },
            }

    def _create_academic_orders(self, orders_vals, confirm=False):
        """Background job of the academic order wizards: one order per student, each on its own
        savepoint so a failing student does not stop the rest. The summary returned is the
        message base_bg sends to the user.

        :param orders_vals: list of dicts with the `order_vals` of an order, the `student_ids`
            that get it and the `group_ids` of its lines, which the duplicate check of
            `academic.group` reads while the job waits
        """
        vals_by_student = {
            student_id: entry["order_vals"] for entry in orders_vals for student_id in entry["student_ids"]
        }
        orders = self.env["sale.order"]
        failed = []
        for student in self:
            try:
                with self.env.cr.savepoint():
                    order = self.env["sale.order"].create(
                        {**copy.deepcopy(vals_by_student[student.id]), "partner_id": student.id}
                    )
                    if confirm:
                        order.action_confirm()
            except Exception as e:
                # base_bg retries the whole job on database contention
                if self.env["bg.job"]._is_transient_error(e):
                    raise
                _logger.warning("Academic order of student %s failed", student.id, exc_info=True)
                failed.append((student, e))
            else:
                orders |= order
        message = escape(self.env._("%(count)s academic order(s) created.", count=len(orders)))
        if failed:
            message += Markup("<br/>%s<ul>%s</ul>") % (
                self.env._("These students failed: once fixed, run the wizard again for them."),
                Markup().join(
                    Markup("<li>%s: %s</li>") % (student.sudo().display_name, error) for student, error in failed
                ),
            )
        return message
