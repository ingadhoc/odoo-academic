##############################################################################
# For copyright and license notices, see __manifest__.py file in module root
# directory
##############################################################################
from odoo import api, fields, models
from odoo.exceptions import UserError


class ResCompany(models.Model):
    _inherit = "res.company"

    require_student_on_invoices = fields.Boolean(default=True)
    academic_grouped_invoice_notice = fields.Boolean(
        string="Group invoice notice by payment responsible",
        help="Academic invoices are no longer sent one by one with the subscription plan template. A daily "
        "scheduled action sends each payment responsible a single notice with every pending invoice of the "
        "students they are responsible for.",
    )
    academic_grouped_invoice_notice_template_id = fields.Many2one(
        "mail.template",
        string="Grouped Invoice Notice Template",
        domain="[('model', '=', 'res.partner')]",
        default=lambda self: self.env.ref(
            "academic_sale_subscription.email_template_grouped_invoice_notice", raise_if_not_found=False
        ),
    )
    academic_grouped_invoice_notice_date_from = fields.Date(
        string="Group Invoice Notice From",
        help="Invoices issued before this date are left out of the grouped notice, so turning the setting on "
        "does not mail the whole history. It is set to the activation day and can be moved back.",
    )

    @api.constrains("academic_grouped_invoice_notice", "academic_grouped_invoice_notice_template_id")
    def _check_grouped_invoice_notice_template(self):
        """Without the template the notice silently stops sending academic invoices."""
        if self.filtered(
            lambda c: c.academic_grouped_invoice_notice and not c.academic_grouped_invoice_notice_template_id
        ):
            raise UserError(self.env._("Set a grouped invoice notice template before grouping the invoice notice."))

    @api.model_create_multi
    def create(self, vals_list):
        companies = super().create(vals_list)
        companies._set_grouped_invoice_notice_date_from()
        return companies

    def write(self, vals):
        res = super().write(vals)
        if vals.get("academic_grouped_invoice_notice"):
            self._set_grouped_invoice_notice_date_from()
        return res

    def _set_grouped_invoice_notice_date_from(self):
        """The cut-off date defaults to the activation day: what was invoiced before went out as it used to."""
        today = fields.Date.context_today(self)
        for company in self:
            if company.academic_grouped_invoice_notice and not company.academic_grouped_invoice_notice_date_from:
                company.academic_grouped_invoice_notice_date_from = today

    @api.constrains("require_student_on_invoices")
    def _check_invoices_with_student(self):
        cia_require_students = self.filtered("require_student_on_invoices")
        if cia_require_students:
            invoices = self.env["account.move"].search(
                [
                    ("company_id", "in", cia_require_students.ids),
                    ("move_type", "in", ["out_invoice", "out_refund"]),
                    ("student_id", "=", False),
                ],
                limit=1,
            )
            if invoices:
                raise UserError(
                    self.env._(
                        "You cannot mark require student on invoices if there are already invoices without students."
                    )
                )
