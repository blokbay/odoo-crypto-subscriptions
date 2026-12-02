# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
from odoo import fields, models


class PaymentTransaction(models.Model):
    _inherit = 'payment.transaction'

    def _set_done(self, *args, **kwargs):
        """ A renewal paid (Blokbay or any other provider): the subscription moves to the next period at once, before the
        reconciliation of the invoice done later by Odoo. """
        txs = super()._set_done(*args, **kwargs)
        for tx in txs:
            docs = list(tx.invoice_ids.filtered('blokbay_subscription_id')) + list(tx.sale_order_ids.filtered('blokbay_subscription_id'))
            for doc in docs:
                sub = doc.blokbay_subscription_id.sudo()
                if doc._name == 'account.move':
                    due = doc.amount_residual
                else:
                    others = doc.transaction_ids.filtered(lambda t: t.state == 'done' and t != tx)
                    due = doc.amount_total - sum(others.mapped('amount'))
                if doc.currency_id.compare_amounts(tx.amount, due) >= 0:
                    sub._register_payment(doc, fields.Date.context_today(tx))
        return txs
