# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
import logging

from odoo import http
from odoo.exceptions import AccessError, MissingError, UserError, ValidationError
from odoo.http import request

from odoo.addons.payment.controllers.post_processing import PaymentPostProcessing
from odoo.addons.portal.controllers.portal import CustomerPortal

_logger = logging.getLogger(__name__)


class BlokbaySubscriptionPortal(CustomerPortal):

    def _blokbay_sub_domain(self):
        partner = request.env.user.partner_id
        return [('partner_id', 'child_of', [partner.commercial_partner_id.id])]

    def _prepare_home_portal_values(self, counters):
        values = super()._prepare_home_portal_values(counters)
        if 'blokbay_subscription_count' in counters:
            values['blokbay_subscription_count'] = request.env['blokbay.subscription'].sudo().search_count(self._blokbay_sub_domain())
        return values

    @http.route(['/my/crypto-subscriptions'], type='http', auth='user', website=True)
    def blokbay_subscriptions(self, **kw):
        values = self._prepare_portal_layout_values()
        values.update({
            'subscriptions': request.env['blokbay.subscription'].sudo().search(self._blokbay_sub_domain()),
            'page_name': 'blokbay_subscriptions',
        })
        return request.render('payment_blokbay_subscription.portal_my_subscriptions', values)

    def _blokbay_sub(self, sub_id, access_token):
        try:
            return self._document_check_access('blokbay.subscription', sub_id, access_token=access_token)
        except (AccessError, MissingError):
            return None

    @http.route(['/my/crypto-subscriptions/<int:sub_id>'], type='http', auth='public', website=True)
    def blokbay_subscription(self, sub_id, access_token=None, error=None, **kw):
        sub = self._blokbay_sub(sub_id, access_token)
        if not sub:
            return request.redirect('/my')
        values = self._prepare_portal_layout_values()
        values.update({
            'sub': sub, 'renewal': sub._open_renewal(), 'error': error, 'access_token': access_token or '',
            'page_name': 'blokbay_subscription', 'token': access_token,
        })
        return request.render('payment_blokbay_subscription.portal_my_subscription', values)

    @http.route(['/my/crypto-subscriptions/<int:sub_id>/pay'], type='http', auth='public', website=True, sitemap=False)
    def blokbay_subscription_pay(self, sub_id, access_token=None, **kw):
        """ Link "Pay now" of the emails and of the portal: always a new, valid Blokbay payment. """
        sub = self._blokbay_sub(sub_id, access_token)
        if not sub:
            return request.redirect('/my')
        try:
            tx, url = sub._blokbay_start_payment()
        except (UserError, ValidationError):
            _logger.info("Blokbay subscriptions: no payment started for %s", sub.name, exc_info=True)
            return request.redirect(sub.get_portal_url(query_string='&error=pay'))
        PaymentPostProcessing.monitor_transaction(tx)
        return request.redirect(url, local=False)

    @http.route(['/my/crypto-subscriptions/<int:sub_id>/cancel'], type='http', auth='public', methods=['POST'], website=True)
    def blokbay_subscription_cancel(self, sub_id, access_token=None, **kw):
        sub = self._blokbay_sub(sub_id, access_token)
        if not sub:
            return request.redirect('/my')
        sub.action_customer_cancel()
        return request.redirect(sub.get_portal_url())

    # === Odoo Enterprise subscriptions: pay the open renewal invoice in crypto === #

    @http.route(['/my/orders/<int:order_id>/blokbay-pay'], type='http', auth='public', website=True, sitemap=False)
    def blokbay_enterprise_pay(self, order_id, access_token=None, **kw):
        try:
            order = self._document_check_access('sale.order', order_id, access_token=access_token)
        except (AccessError, MissingError):
            return request.redirect('/my')
        invoice = order._blokbay_enterprise_invoice()
        if not invoice:
            return request.redirect(order.get_portal_url())
        try:
            provider = request.env['payment.provider'].sudo().search([
                ('code', '=', 'blokbay'), ('state', 'in', ('enabled', 'test')), ('company_id', '=', invoice.company_id.id)], limit=1)
            if not provider:
                raise UserError("no provider")
            Tx = request.env['payment.transaction'].sudo()
            tx = Tx.create({
                'provider_id': provider.id, 'payment_method_id': request.env.ref('payment_blokbay.payment_method_blokbay_crypto').id,
                'amount': invoice.amount_residual, 'currency_id': invoice.currency_id.id, 'partner_id': invoice.partner_id.id,
                'operation': 'online_redirect', 'reference': Tx._compute_reference('blokbay', prefix=invoice.name),
                'invoice_ids': [(6, 0, invoice.ids)], 'landing_route': order.get_portal_url(),
            })
            url = tx._get_specific_rendering_values({})['api_url']
        except (UserError, ValidationError):
            _logger.info("Blokbay subscriptions: no payment started for %s", order.name, exc_info=True)
            return request.redirect(order.get_portal_url())
        PaymentPostProcessing.monitor_transaction(tx)
        return request.redirect(url, local=False)
