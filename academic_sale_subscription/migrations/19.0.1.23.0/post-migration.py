from odoo import SUPERUSER_ID, api
from odoo.addons.academic_sale_subscription.hooks import _set_grouped_invoice_notice_template


def migrate(cr, version):
    # the template only came from the post_init_hook: a base installed before it would let the setting be
    # turned on with no template, and the notice would stop sending invoices without saying so
    _set_grouped_invoice_notice_template(api.Environment(cr, SUPERUSER_ID, {}))
