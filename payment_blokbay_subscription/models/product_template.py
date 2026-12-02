# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .subscription import PERIOD_SELECTION


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    blokbay_sub_period = fields.Selection(
        PERIOD_SELECTION, string="Crypto Subscription",
        help="Sold as a subscription renewed every week, month or year. Each renewal is paid by the customer in crypto with a "
             "Pay now link (no automatic charge).")
    blokbay_sub_length = fields.Integer(string="Number of Payments", default=0,
                                        help="Payments in total, the first one included. 0 = until cancelled.")

    @api.constrains('blokbay_sub_length')
    def _check_blokbay_sub_length(self):
        if any(p.blokbay_sub_length < 0 or p.blokbay_sub_length > 1000 for p in self):
            raise ValidationError(_("Number of payments: from 0 to 1000."))
