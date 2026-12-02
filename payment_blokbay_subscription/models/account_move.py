# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
from odoo import fields, models


class AccountMove(models.Model):
    _inherit = 'account.move'

    blokbay_subscription_id = fields.Many2one('blokbay.subscription', string="Crypto Subscription", readonly=True, copy=False, index='btree_not_null')
