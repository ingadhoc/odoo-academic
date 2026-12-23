##############################################################################
# For copyright and license notices, see __manifest__.py file in module root
# directory
##############################################################################
from unittest.mock import patch

from odoo import Command, fields
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import mute_logger


@tagged("post_install", "-at_install")
class TestGroupedInvoiceNotice(TransactionCase):
    """Con el aviso agrupado, cada responsable de pago recibe un solo mail por corrida con las facturas
    pendientes de sus alumnos."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Partner = cls.env["res.partner"]
        cls.company = cls.env.company
        cls.company.academic_grouped_invoice_notice_template_id = cls.env.ref(
            "academic_sale_subscription.email_template_grouped_invoice_notice"
        )
        cls.company.academic_grouped_invoice_notice = True

        cls.relationship = cls.env["res.partner.relationship"].create({"name": "Test Notice Relationship"})
        cls.paying_role = cls.env.ref("academic.paying_role")

        cls.family = Partner.create({"name": "Family Notice", "partner_type": "family"})
        cls.responsible = Partner.create(
            {
                "name": "Responsible Notice",
                "partner_type": "parent",
                "vat": "20-33333333-3",
                "email": "responsible.notice@example.com",
            }
        )
        cls.student = Partner.create({"name": "Student Notice", "partner_type": "student", "parent_id": cls.family.id})
        cls.sibling = Partner.create({"name": "Sibling Notice", "partner_type": "student", "parent_id": cls.family.id})
        cls._link(cls.responsible, cls.student | cls.sibling)

        cls.journal = cls.env["account.journal"].search(
            [("type", "=", "sale"), ("company_id", "=", cls.company.id)], limit=1
        )
        cls.account = cls.env["account.account"].search(
            [("account_type", "=", "income"), ("company_ids", "in", [cls.company.id])], limit=1
        )
        # invoices already in the base would enter the notice and count as mails of the test
        cls.env["account.move"].search(cls.env["res.partner"]._get_grouped_invoice_notice_domain()).is_move_sent = True

    @classmethod
    def _link(cls, responsible, students):
        cls.env["res.partner.link"].create(
            [
                {
                    "student_id": student.id,
                    "partner_id": responsible.id,
                    "relationship_id": cls.relationship.id,
                    "role_ids": [Command.set(cls.paying_role.ids)],
                }
                for student in students
            ]
        )

    def _create_responsible(self, name, vat):
        return self.env["res.partner"].create(
            {
                "name": name,
                "partner_type": "parent",
                "vat": vat,
                "email": f"{vat}@example.com",
            }
        )

    def _create_posted_invoice(self, student, responsible=None, invoice_date=None):
        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": (responsible or self.responsible).id,
                "student_id": student.id,
                "journal_id": self.journal.id,
                "invoice_date": invoice_date or fields.Date.context_today(self.env.user),
                "invoice_line_ids": [
                    Command.create(
                        {"name": "Test fee", "quantity": 1, "price_unit": 100.0, "account_id": self.account.id}
                    )
                ],
            }
        )
        move.action_post()
        return move

    def _fake_pdf(self, moves):
        """What Odoo's sending leaves behind: the attachment that invoice_pdf_report_id reads, and the
        invoice already marked as sent (_link_invoice_documents does it when the pdf is created)."""
        self.env["ir.attachment"].create(
            [
                {
                    "name": f"{move.name}.pdf",
                    "raw": b"%PDF-1.4 test",
                    "mimetype": "application/pdf",
                    "res_model": "account.move",
                    "res_id": move.id,
                    "res_field": "invoice_pdf_report_file",
                }
                for move in moves
            ]
        )
        moves.invalidate_recordset(fnames=["invoice_pdf_report_id", "invoice_pdf_report_file"])
        moves.is_move_sent = True

    def _notes(self, move, body):
        """Notes of this body on the invoice: built here so the test does not depend on the active language."""
        return move.message_ids.filtered(lambda message: body in (message.body or ""))

    def _patch_pdf(self, pdf_for=None):
        """Replace the pdf rendering: it is Odoo's and needs wkhtmltopdf."""

        def generate(moves, **kwargs):
            self._fake_pdf(moves if pdf_for is None else moves & pdf_for)

        return patch.object(type(self.env["account.move.send"]), "_generate_and_send_invoices", side_effect=generate)

    def _run_notice(self, pdf_for=None):
        """Run the cron with the pdf rendering and the mail replaced."""
        sent_mails = []

        def send_mail(template, res_id, **kwargs):
            sent_mails.append((self.env["res.partner"].browse(res_id), template.env.context, kwargs))
            return self.env["mail.mail"]

        with (
            self._patch_pdf(pdf_for),
            patch.object(type(self.env["mail.template"]), "send_mail", autospec=True, side_effect=send_mail),
        ):
            self.env["res.partner"]._cron_send_grouped_invoice_notice()
        return sent_mails

    def test_01_one_mail_per_responsible_with_every_invoice(self):
        """Dos hermanos del mismo responsable entran en un solo aviso."""
        moves = self._create_posted_invoice(self.student) | self._create_posted_invoice(self.sibling)

        sent_mails = self._run_notice()

        self.assertEqual(len(sent_mails), 1)
        partner, context, _kwargs = sent_mails[0]
        self.assertEqual(partner, self.responsible)
        self.assertEqual(set(context["grouped_invoice_notice_move_ids"]), set(moves.ids))
        self.assertTrue(all(moves.mapped("is_move_sent")))

    def test_02_each_responsible_gets_their_own_mail(self):
        """Dos responsables del mismo alumno reciben cada uno su aviso con la misma factura."""
        second = self._create_responsible("Second Responsible Notice", "20-44444444-4")
        self._link(second, self.student)
        move = self._create_posted_invoice(self.student)

        sent_mails = self._run_notice()

        notified = self.env["res.partner"].union(*[partner for partner, _ctx, _kw in sent_mails])
        self.assertEqual(notified, self.responsible | second)
        for _partner, context, _kwargs in sent_mails:
            self.assertEqual(context["grouped_invoice_notice_move_ids"], move.ids)

    def test_03_the_second_run_sends_nothing(self):
        """La factura queda marcada como enviada: la corrida del dia siguiente no la toma."""
        self._create_posted_invoice(self.student)
        self.assertEqual(len(self._run_notice()), 1)

        self.assertFalse(self._run_notice())

    def test_04_invoices_before_the_cut_off_date_stay_out(self):
        """La primera corrida no manda el historico: lo anterior a la activacion no entra."""
        self.company.academic_grouped_invoice_notice_date_from = "2099-01-01"
        move = self._create_posted_invoice(self.student)

        self.assertFalse(self._run_notice())

        self.assertFalse(move.is_move_sent)

    def test_05_paid_invoices_stay_out(self):
        """Lo que ya esta pago no vuelve en el aviso."""
        move = self._create_posted_invoice(self.student)
        self.env["account.payment.register"].with_context(active_model="account.move", active_ids=move.ids).create(
            {}
        )._create_payments()
        self.assertNotIn(move.payment_state, ["not_paid", "partial"])

        self.assertFalse(self._run_notice())

    def test_06_responsible_without_email_is_noted_once(self):
        """Sin mail no hay aviso: queda la nota, la factura sigue sin enviar y la nota no se repite."""
        self.responsible.email = False
        move = self._create_posted_invoice(self.student)
        body = self.env._(
            "The grouped invoice notice was not sent: %s has no email address.", self.responsible.display_name
        )

        self.assertFalse(self._run_notice())

        self.assertFalse(move.is_move_sent)
        self.assertEqual(len(self._notes(move, body)), 1)
        self._run_notice()
        self.assertEqual(len(self._notes(move, body)), 1, "the daily run must not pile the same note up on the invoice")

    def test_07_student_without_responsible_is_noted(self):
        """Un alumno sin responsable de pago no se pierde en silencio."""
        orphan = self.env["res.partner"].create(
            {"name": "Orphan Notice", "partner_type": "student", "parent_id": self.family.id}
        )
        move = self._create_posted_invoice(orphan)
        body = self.env._(
            "The grouped invoice notice was not sent: %s has no payment responsible.", orphan.display_name
        )

        self.assertFalse(self._run_notice())

        self.assertFalse(move.is_move_sent)
        self.assertEqual(len(self._notes(move, body)), 1)

    @mute_logger("odoo.addons.academic_sale_subscription.models.res_partner")
    def test_08_an_invoice_without_pdf_is_left_out(self):
        """El proforma del fallback no queda en la factura: esa factura espera, el resto del aviso sale."""
        with_pdf = self._create_posted_invoice(self.student)
        without_pdf = self._create_posted_invoice(self.sibling)

        sent_mails = self._run_notice(pdf_for=with_pdf)

        self.assertEqual(len(sent_mails), 1)
        self.assertEqual(sent_mails[0][1]["grouped_invoice_notice_move_ids"], with_pdf.ids)
        self.assertTrue(with_pdf.is_move_sent)
        self.assertFalse(without_pdf.is_move_sent)
        body = self.env._("The grouped invoice notice was not sent: the invoice pdf could not be generated.")
        self.assertEqual(len(self._notes(without_pdf, body)), 1)

    def test_09_the_batch_leaves_the_rest_for_the_next_run(self):
        """Un lote toma responsables enteros y deja al resto para la corrida que el cron se dispara solo."""
        second = self._create_responsible("Batched Responsible", "20-55555555-5")
        other_student = self.env["res.partner"].create(
            {"name": "Batched Student", "partner_type": "student", "parent_id": self.family.id}
        )
        self._link(second, other_student)
        self._create_posted_invoice(self.student)
        self._create_posted_invoice(other_student, responsible=second)
        self.env["ir.config_parameter"].sudo().set_param(
            "academic_sale_subscription.grouped_invoice_notice_batch_size", 1
        )

        self.assertEqual(len(self._run_notice()), 1)

        self.assertEqual(len(self._run_notice()), 1)
        self.assertFalse(self._run_notice())

    def test_10_the_batch_keeps_a_family_together(self):
        """El corte del lote no parte a un alumno con dos responsables: los dos entran en la misma corrida."""
        second = self._create_responsible("Shared Responsible", "20-66666666-6")
        third = self._create_responsible("Other Responsible", "20-77777777-7")
        self._link(second, self.student)
        other_student = self.env["res.partner"].create(
            {"name": "Other Student", "partner_type": "student", "parent_id": self.family.id}
        )
        self._link(third, other_student)
        shared = self._create_posted_invoice(self.student)
        self._create_posted_invoice(other_student, responsible=third)
        self.env["ir.config_parameter"].sudo().set_param(
            "academic_sale_subscription.grouped_invoice_notice_batch_size", 1
        )

        runs = [self._run_notice() for _ in range(3)]

        notified = [self.env["res.partner"].union(*[partner for partner, _ctx, _kw in run]) for run in runs if run]
        self.assertEqual(len(notified), 2, "the family in one run, the other responsible in the next")
        self.assertIn(self.responsible | second, notified, "a student with two responsibles is not split")
        self.assertIn(third, notified)
        self.assertTrue(shared.is_move_sent)

    def test_11_the_template_is_rendered_and_the_pdfs_go_with_it(self):
        """El mail que sale lleva la plantilla armada de verdad, cada hijo y los pdf adjuntos."""
        moves = self._create_posted_invoice(self.student) | self._create_posted_invoice(self.sibling)
        Mail = self.env["mail.mail"]
        mails_before = Mail.search([])

        with self._patch_pdf():
            self.env["res.partner"]._cron_send_grouped_invoice_notice()

        mail = Mail.search([("model", "=", "res.partner"), ("res_id", "=", self.responsible.id)]) - mails_before
        self.assertEqual(len(mail), 1)
        for name in moves.mapped("student_id.name") + moves.mapped("name"):
            self.assertIn(name, mail.body_html)
        self.assertEqual(len(mail.attachment_ids), len(moves), "one pdf copy per invoice of the notice")

    @mute_logger("odoo.addons.academic_sale_subscription.models.res_partner")
    def test_12_a_notice_that_fails_leaves_the_invoice_unsent(self):
        """Odoo marca la factura al generar el pdf: si despues el mail no sale, vuelve a quedar sin enviar."""
        move = self._create_posted_invoice(self.student)

        def explode(*args, **kwargs):
            raise ValueError("the template could not be rendered")

        with (
            self._patch_pdf(),
            patch.object(type(self.env["mail.template"]), "send_mail", autospec=True, side_effect=explode),
        ):
            self.env["res.partner"]._cron_send_grouped_invoice_notice()

        self.assertFalse(move.is_move_sent, "nothing was mailed: the next run has to take it again")
        body = self.env._("The grouped invoice notice could not be sent: the next run retries it.")
        self.assertEqual(len(self._notes(move, body)), 1)

    def test_13_a_responsible_without_email_does_not_note_what_the_other_one_got(self):
        """Si un alumno tiene un responsable sin mail y otro con mail, la factura si se envio."""
        second = self._create_responsible("Mailless Responsible", "20-88888888-8")
        second.email = False
        self._link(second, self.student)
        move = self._create_posted_invoice(self.student)

        sent_mails = self._run_notice()

        self.assertEqual(len(sent_mails), 1)
        self.assertEqual(sent_mails[0][0], self.responsible)
        self.assertTrue(move.is_move_sent)
        body = self.env._("The grouped invoice notice was not sent: %s has no email address.", second.display_name)
        self.assertFalse(self._notes(move, body), "the invoice did reach the other responsible")

    def test_14_with_the_setting_off_nothing_is_grouped(self):
        """Sin el tilde, el cron no toca ninguna factura y el envio sigue siendo el de siempre."""
        self.company.academic_grouped_invoice_notice = False
        move = self._create_posted_invoice(self.student)

        self.assertFalse(self._run_notice())

        self.assertFalse(move.is_move_sent)
        self.assertFalse(move.grouped_invoice_notice_warned)
