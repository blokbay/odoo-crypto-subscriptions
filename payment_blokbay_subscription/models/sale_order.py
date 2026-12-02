# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
from odoo import _, fields, models

from . import schedule


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    blokbay_subscription_id = fields.Many2one('blokbay.subscription', string="Renewal of", readonly=True, copy=False, index='btree_not_null')
    blokbay_subscription_ids = fields.One2many('blokbay.subscription', 'sale_order_id', string="Crypto Subscription")
    blokbay_subscription_count = fields.Integer(string="Crypto Subscriptions", compute='_compute_blokbay_subscription_count')

    def _compute_blokbay_subscription_count(self):
        for order in self:
            order.blokbay_subscription_count = len(order.blokbay_subscription_ids)

    def action_confirm(self):
        res = super().action_confirm()
        self._blokbay_create_subscriptions()
        return res

    def _blokbay_create_subscriptions(self, today=None):
        """ One subscription per order line with a crypto subscription product. The order itself is the first payment.
        Renewal orders created by a subscription never start a new one. """
        Sub = self.env['blokbay.subscription'].sudo()
        for order in self.filtered(lambda o: not o.blokbay_subscription_id):
            for line in order.order_line.filtered(lambda l: not l.display_type and l.product_id.product_tmpl_id.blokbay_sub_period):
                if Sub.search_count([('sale_line_id', '=', line.id)]):
                    continue
                tmpl = line.product_id.product_tmpl_id
                paid = today or fields.Date.context_today(order)
                plan = schedule.start(paid, tmpl.blokbay_sub_period)
                sub = Sub.create({
                    'partner_id': order.partner_id.id, 'company_id': order.company_id.id, 'currency_id': order.currency_id.id,
                    'product_id': line.product_id.id, 'quantity': line.product_uom_qty, 'price_unit': line.price_unit,
                    'tax_ids': [(6, 0, line.tax_id.ids)], 'period': tmpl.blokbay_sub_period, 'length': tmpl.blokbay_sub_length,
                    'payments': 1, 'start_date': paid, 'next_date': plan['next'], 'anchor': plan['anchor'],
                    'sale_order_id': order.id, 'sale_line_id': line.id,
                })
                if sub.length == 1:
                    sub.state = 'done'
                order.message_post(body=_("Crypto subscription %(name)s created. Next payment: %(date)s.", name=sub.name, date=fields.Date.to_string(sub.next_date)))

    def action_view_blokbay_subscriptions(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'res_model': 'blokbay.subscription', 'name': _("Crypto Subscriptions"),
            'domain': [('sale_order_id', '=', self.id)], 'view_mode': 'tree,form',
        }

    # === Odoo Enterprise subscriptions (sale_subscription), optional === #

    def _blokbay_enterprise_invoice(self):
        """ Open invoice of an Odoo Enterprise subscription (sale_subscription installed) that the customer can pay in crypto by hand.
        False without that module. """
        self.ensure_one()
        if 'is_subscription' not in self._fields or not self.is_subscription:
            return False
        invoices = self.invoice_ids.filtered(lambda m: m.move_type == 'out_invoice' and m.state == 'posted'
                                             and m.payment_state in ('not_paid', 'partial') and not m.currency_id.is_zero(m.amount_residual))
        return invoices.sorted('id')[-1:] if invoices else False
