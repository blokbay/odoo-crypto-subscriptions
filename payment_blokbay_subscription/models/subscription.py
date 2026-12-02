# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Crypto subscriptions: renewals paid by the customer with a Blokbay link, never charged automatically."""
import logging

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from . import blokbay_status, schedule

_logger = logging.getLogger(__name__)

PERIOD_SELECTION = [('week', "Week"), ('month', "Month"), ('year', "Year")]


class BlokbaySubscription(models.Model):
    _name = 'blokbay.subscription'
    _description = "Crypto Subscription"
    _inherit = ['portal.mixin', 'mail.thread']
    _order = 'id desc'

    name = fields.Char(string="Reference", required=True, copy=False, readonly=True, default=lambda self: _("New"))
    partner_id = fields.Many2one('res.partner', string="Customer", required=True, tracking=True, index=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one('res.currency', required=True)
    product_id = fields.Many2one('product.product', string="Product", required=True)
    quantity = fields.Float(default=1.0, digits='Product Unit of Measure')
    price_unit = fields.Float(string="Unit Price", digits='Product Price')
    tax_ids = fields.Many2many('account.tax', string="Taxes")
    period = fields.Selection(PERIOD_SELECTION, required=True, default='month')
    length = fields.Integer(string="Number of Payments", help="0 = until cancelled.")
    payments = fields.Integer(string="Payments Received", readonly=True, default=1)
    start_date = fields.Date(default=fields.Date.context_today, readonly=True)
    next_date = fields.Date(string="Next Payment", tracking=True)
    anchor = fields.Integer(string="Billing Day", readonly=True)
    state = fields.Selection([
        ('active', "Active"), ('suspended', "Suspended"), ('pending_cancel', "Ends at Period End"),
        ('cancelled', "Cancelled"), ('expired', "Expired"), ('done', "Completed"),
    ], default='active', required=True, tracking=True, index=True)
    suspended_date = fields.Date(string="Suspended on", readonly=True)
    reminders = fields.Char(readonly=True, copy=False)
    sale_order_id = fields.Many2one('sale.order', string="Origin Order", readonly=True, copy=False)
    sale_line_id = fields.Many2one('sale.order.line', string="Sales Order Line", readonly=True, copy=False, index=True)
    renewal_move_id = fields.Many2one('account.move', string="Open Renewal Invoice", readonly=True, copy=False)
    renewal_order_id = fields.Many2one('sale.order', string="Open Renewal Order", readonly=True, copy=False)
    move_ids = fields.One2many('account.move', 'blokbay_subscription_id', string="Renewal Invoices")
    order_ids = fields.One2many('sale.order', 'blokbay_subscription_id', string="Renewal Orders")
    amount_display = fields.Char(string="Amount", compute='_compute_amount_display')

    _sql_constraints = [('sale_line_uniq', 'unique(sale_line_id)', "One subscription per order line.")]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals['name'] == _("New"):
                vals['name'] = self.env['ir.sequence'].sudo().next_by_code('blokbay.subscription') or '/'
        return super().create(vals_list)

    def _compute_access_url(self):
        super()._compute_access_url()
        for sub in self:
            sub.access_url = '/my/crypto-subscriptions/%s' % sub.id

    @api.depends('price_unit', 'quantity', 'currency_id', 'period')
    def _compute_amount_display(self):
        labels = dict(self._fields['period']._description_selection(self.env))
        for sub in self:
            amount = sub.currency_id.round(sub.price_unit * sub.quantity) if sub.currency_id else 0
            sub.amount_display = _("%(amount)s %(currency)s per %(period)s (plus taxes)", amount=amount, currency=sub.currency_id.name or '', period=(labels.get(sub.period) or '').lower())

    # === Settings === #

    def _cfg(self):
        c = self.company_id
        return {'invoice_days': c.blokbay_sub_invoice_days, 'reminder_days': c.blokbay_sub_reminder_days or '',
                'grace_days': c.blokbay_sub_grace_days, 'expire_days': c.blokbay_sub_expire_days}

    def _plan(self):
        self.ensure_one()
        return {'status': self.state, 'next': self.next_date, 'anchor': self.anchor, 'payments': self.payments, 'length': self.length,
                'period': self.period, 'suspended': self.suspended_date, 'renewal': bool(self._open_renewal()),
                'reminders': [int(x) for x in (self.reminders or '').split(',') if x.isdigit()]}

    # === Renewal documents === #

    def _open_renewal(self):
        self.ensure_one()
        move, order = self.renewal_move_id, self.renewal_order_id
        if move and move.state == 'posted' and move.payment_state not in ('paid', 'in_payment', 'reversed'):
            return move
        if order and (order.state in ('draft', 'sent') or (order.state == 'sale' and not self._order_paid(order))):
            return order
        return False

    def _amount_due(self, doc):
        if doc._name == 'account.move':
            return doc.amount_residual
        return doc.amount_total - sum(doc.transaction_ids.filtered(lambda t: t.state == 'done').mapped('amount'))

    def _order_paid(self, order):
        """ A confirmed order is not a paid order: the done transactions must cover its total, or its invoices must be paid. """
        if order.currency_id.compare_amounts(self._amount_due(order), 0) <= 0:
            return True
        invoices = order.invoice_ids.filtered(lambda m: m.move_type == 'out_invoice' and m.state == 'posted')
        return bool(invoices) and all(m.payment_state in ('paid', 'in_payment') for m in invoices) \
            and order.currency_id.compare_amounts(sum(invoices.mapped('amount_total')), order.amount_total) >= 0

    def _create_renewal(self, today):
        self.ensure_one()
        line = {'product_id': self.product_id.id, 'name': '%s - %s' % (self.product_id.display_name, self.name), 'price_unit': self.price_unit}
        if self.company_id.blokbay_sub_document == 'order':
            order = self.env['sale.order'].sudo().with_company(self.company_id).create({
                'partner_id': self.partner_id.id, 'company_id': self.company_id.id, 'origin': self.name,
                'blokbay_subscription_id': self.id,
                # The renewal is confirmed by its payment, never by a signature alone.
                'require_signature': False, 'require_payment': True,
                'order_line': [(0, 0, dict(line, product_uom_qty=self.quantity, tax_id=[(6, 0, self.tax_ids.ids)]))],
            })
            if order.currency_id != self.currency_id:
                order.message_post(body=_("The currency of the subscription is %s: check the pricelist of the customer.", self.currency_id.name))
            self.renewal_order_id = order
            return order
        move = self.env['account.move'].sudo().with_company(self.company_id).create({
            'move_type': 'out_invoice', 'partner_id': self.partner_id.id, 'company_id': self.company_id.id,
            'currency_id': self.currency_id.id, 'invoice_date': today, 'invoice_date_due': max(today, self.next_date),
            'invoice_origin': self.name, 'blokbay_subscription_id': self.id,
            'invoice_line_ids': [(0, 0, dict(line, quantity=self.quantity, tax_ids=[(6, 0, self.tax_ids.ids)]))],
        })
        move.action_post()
        self.renewal_move_id = move
        return move

    def _cancel_renewal(self):
        for sub in self:
            doc = sub._open_renewal()
            if not doc:
                continue
            try:
                with self.env.cr.savepoint():
                    if doc._name == 'account.move':
                        doc.button_draft()
                        doc.button_cancel()
                    else:
                        doc._action_cancel() if hasattr(doc, '_action_cancel') else doc.action_cancel()
            except Exception:  # noqa: BLE001 - a locked document stays as it is; the subscription is cancelled anyway
                _logger.warning("Blokbay subscriptions: could not cancel %s of %s", doc.display_name, sub.name, exc_info=True)

    # === Daily job === #

    @api.model
    def _cron_run(self, today=None):
        subs = self.search([('state', 'in', schedule.LIVE)], limit=2000)
        for sub in subs:
            try:
                with self.env.cr.savepoint():
                    sub._run_one(today or fields.Date.context_today(sub))
            except Exception:  # noqa: BLE001 - one broken subscription must not stop the others
                _logger.exception("Blokbay subscriptions: renewal of %s failed", sub.name)

    def _run_one(self, today):
        self.ensure_one()
        self._sync_paid_documents()
        action = schedule.decide(self._plan(), today, self._cfg())
        kind = action['action']
        if kind == 'invoice':
            self._create_renewal(today)
            self.reminders = ''
            self._notify('renewal')
        elif kind == 'remind':
            done = [int(x) for x in (self.reminders or '').split(',') if x.isdigit()] + action['mark']
            self.reminders = ','.join(str(x) for x in sorted(set(done)))
            self._notify('reminder')
        elif kind == 'suspend':
            self.write({'state': 'suspended', 'suspended_date': today})
            self._notify('suspended')
        elif kind == 'expire':
            self._cancel_renewal()
            self.state = 'expired'
            self._notify('expired')
        elif kind == 'end':
            self.state = 'done'
        elif kind == 'cancel':
            self._cancel_renewal()
            self.state = 'cancelled'
        return kind

    def _sync_paid_documents(self):
        """ A renewal paid in another way (bank transfer registered by hand, other provider) counts as paid too. """
        for sub in self:
            move, order = sub.renewal_move_id, sub.renewal_order_id
            if move and move.state == 'posted' and move.payment_state in ('paid', 'in_payment'):
                sub._register_payment(move)
            elif order and order.state == 'sale' and sub._order_paid(order):
                sub._register_payment(order)

    # === Payments === #

    def _register_payment(self, doc, paid=None):
        """ The open renewal document `doc` is paid: next period. Old or unknown documents change nothing. """
        self.ensure_one()
        if not doc or doc not in (self.renewal_move_id, self.renewal_order_id) or self.state not in ('active', 'suspended', 'pending_cancel'):
            return False
        paid = paid or fields.Date.context_today(self)
        res = schedule.after_payment(self._plan(), paid)
        vals = {'next_date': res['next'], 'anchor': res['anchor'], 'payments': res['payments'], 'reminders': '',
                'renewal_move_id': False, 'renewal_order_id': False}
        if self.state == 'suspended':
            vals.update(state='active', suspended_date=False)
        self.write(vals)
        self.message_post(body=_("Renewal %(doc)s paid. Next payment: %(date)s.", doc=doc.display_name, date=fields.Date.to_string(res['next'])))
        return True

    def _blokbay_provider(self):
        self.ensure_one()
        provider = self.env['payment.provider'].sudo().search([
            ('code', '=', 'blokbay'), ('state', 'in', ('enabled', 'test')), ('company_id', '=', self.company_id.id),
        ], limit=1)
        if not provider:
            raise UserError(_("Crypto payments are not available right now."))
        return provider

    def _blokbay_start_payment(self):
        """ "Pay now": a new transaction (new reference, new Blokbay payment) at every click, so an expired payment page never
        blocks the customer. Returns the transaction and the URL of the Blokbay payment page. """
        self.ensure_one()
        doc = self._open_renewal()
        if not doc or self.state not in ('active', 'suspended', 'pending_cancel'):
            raise UserError(_("There is nothing to pay for this subscription."))
        provider = self._blokbay_provider()
        amount = self._amount_due(doc)
        if doc.currency_id.is_zero(amount) or amount < 0:
            raise UserError(_("There is nothing to pay for this subscription."))
        Tx = self.env['payment.transaction'].sudo()
        vals = {
            'provider_id': provider.id, 'payment_method_id': self.env.ref('payment_blokbay.payment_method_blokbay_crypto').id,
            'amount': amount, 'currency_id': doc.currency_id.id, 'partner_id': doc.partner_id.id, 'operation': 'online_redirect',
            'reference': Tx._compute_reference('blokbay', prefix=doc.name),
            'landing_route': self.get_portal_url(),
        }
        vals['invoice_ids' if doc._name == 'account.move' else 'sale_order_ids'] = [(6, 0, doc.ids)]
        tx = Tx.create(vals)
        rendering = tx._get_specific_rendering_values({})
        return tx, rendering['api_url']

    def _pay_url(self):
        self.ensure_one()
        return '%s/my/crypto-subscriptions/%s/pay?access_token=%s' % (self.get_base_url().rstrip('/'), self.id, self._portal_ensure_token())

    # === Customer actions === #

    def action_customer_cancel(self, today=None):
        for sub in self:
            new = schedule.status_after_cancel(sub._plan(), today or fields.Date.context_today(sub))
            if not new:
                continue
            sub._cancel_renewal()
            sub.write({'state': new, 'renewal_move_id': False, 'renewal_order_id': False})
            sub.message_post(body=_("Cancelled by the customer.") if new == 'cancelled' else _("Cancelled by the customer: ends on %s.", fields.Date.to_string(sub.next_date)))
        return True

    def action_cancel(self):
        self._cancel_renewal()
        self.write({'state': 'cancelled'})
        return True

    def action_reactivate(self):
        for sub in self.filtered(lambda s: s.state in ('pending_cancel', 'suspended', 'expired', 'cancelled')):
            sub.write({'state': 'active', 'suspended_date': False, 'next_date': max(sub.next_date or fields.Date.context_today(sub), fields.Date.context_today(sub))})
        return True

    def action_renew_now(self):
        for sub in self.filtered(lambda s: s.state in ('active', 'suspended') and not s._open_renewal()):
            sub._create_renewal(fields.Date.context_today(sub))
            sub.reminders = ''
            sub._notify('renewal')
        return True

    def action_send_reminder(self):
        for sub in self.filtered(lambda s: s._open_renewal()):
            sub._notify('reminder')
        return True

    # === Emails (in the language of the customer) === #

    def _notify(self, kind):
        for sub in self:
            sub.with_context(lang=sub.partner_id.lang or self.env.lang)._notify_one(kind)

    def _portal_renewal_text(self, doc):
        return _("Renewal %(name)s is waiting for payment: %(amount)s.", name=doc.name, amount=self._money(self._amount_due(doc), doc.currency_id))

    def _portal_coin_note(self):
        return blokbay_status.only_my_coins(self.env, _("Pay in crypto (USDT, USDC, ETH, BTC or SOL) from your wallet or an exchange. Every click opens a new payment page."))

    @staticmethod
    def _money(amount, currency):
        decimals = currency.decimal_places if currency else 2
        return '%.*f %s' % (decimals, amount, currency.name if currency else '')

    def _notify_one(self, kind):
        self.ensure_one()
        doc = self._open_renewal()
        amount = self._money(self._amount_due(doc), doc.currency_id) if doc else ''
        due = fields.Date.to_string(self.next_date) if self.next_date else ''
        product = self.product_id.with_context(lang=self.env.lang).display_name
        if kind == 'renewal':
            subject = _("%(product)s: your renewal is ready", product=product)
            text = blokbay_status.only_my_coins(self.env, _("The next payment of your subscription %(name)s (%(product)s) is due on %(date)s: %(amount)s. Pay in crypto (USDT, USDC, ETH, BTC or SOL) from your wallet or an exchange.", name=self.name, product=product, date=due, amount=amount))
        elif kind == 'reminder':
            subject = _("%(product)s: payment reminder", product=product)
            text = _("The payment of your subscription %(name)s (%(product)s), due on %(date)s, has not arrived yet: %(amount)s.", name=self.name, product=product, date=due, amount=amount)
        elif kind == 'suspended':
            subject = _("%(product)s: subscription suspended", product=product)
            text = _("Your subscription %(name)s (%(product)s) is suspended because the payment due on %(date)s has not arrived. Pay now to start again.", name=self.name, product=product, date=due)
        else:
            subject = _("%(product)s: subscription expired", product=product)
            text = _("Your subscription %(name)s (%(product)s) has expired because the renewal was not paid.", name=self.name, product=product)
        body = Markup('<p>%s</p>') % text
        if doc and kind != 'expired':
            body += Markup('<p><a href="%s" style="background:#111;color:#fff;padding:10px 18px;border-radius:6px;text-decoration:none;display:inline-block">%s</a></p>') % (self._pay_url(), _("Pay now"))
        body += Markup('<p><a href="%s">%s</a></p>') % (self.get_base_url().rstrip('/') + self.get_portal_url(), _("Manage your subscription"))
        self.message_post(body=body, subject=subject, partner_ids=self.partner_id.ids, message_type='comment',
                          subtype_xmlid='mail.mt_comment', email_layout_xmlid='mail.mail_notification_light')

