# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
from datetime import date, timedelta
from unittest.mock import patch

from odoo.tests import tagged

from odoo.addons.payment.tests.common import PaymentCommon
from odoo.addons.payment_blokbay_subscription.models import schedule


@tagged('post_install', '-at_install', 'blokbay', 'blokbay_extra')
class TestCryptoSubscription(PaymentCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.usd = cls.env.ref('base.USD')
        cls.usd.active = True
        cls.provider = cls._prepare_provider('blokbay', update_values={
            'blokbay_public_key': 'pk_live_abc123def456', 'blokbay_secret_key': 'sk_live_' + 'a1' * 24,
            'blokbay_webhook_secret': 'whsec_' + 'k' * 40,
        })
        cls.env.company.write({'blokbay_sub_document': 'invoice', 'blokbay_sub_invoice_days': 3, 'blokbay_sub_reminder_days': '0,3',
                               'blokbay_sub_grace_days': 7, 'blokbay_sub_expire_days': 14})
        cls.customer = cls.env['res.partner'].create({'name': 'Ada Buyer', 'email': 'ada@example.com'})
        cls.tmpl = cls.env['product.template'].create({'name': 'Club membership', 'list_price': 25.0, 'blokbay_sub_period': 'month', 'taxes_id': [(5, 0, 0)]})
        cls.n = 0

    def _order(self, tmpl=None, day=date(2027, 1, 31)):
        order = self.env['sale.order'].create({
            'partner_id': self.customer.id, 'date_order': day,
            'order_line': [(0, 0, {'product_id': (tmpl or self.tmpl).product_variant_id.id, 'product_uom_qty': 2, 'price_unit': 25.0, 'tax_id': [(5, 0, 0)]})],
        })
        with patch('odoo.fields.Date.context_today', return_value=day):
            order.action_confirm()
        return order

    def _fake_api(self):
        TestCryptoSubscription.n += 1
        pid = 'gp_test%06d' % TestCryptoSubscription.n
        return {'id': pid, 'url': 'https://blokbay.com/pay/' + pid, 'status': 'pending'}

    def _pay(self, sub):
        calls = []

        def fake(_self, method, path, payload=None, idempotency_key=None):
            calls.append((method, path, payload, idempotency_key))
            return self._fake_api()
        with patch.object(type(self.provider), '_blokbay_request', autospec=True, side_effect=fake):
            tx, url = sub._blokbay_start_payment()
        return tx, url, calls[0]

    def _paid(self, tx):
        api = {'id': tx.provider_reference, 'reference': tx.reference, 'amount': '%.2f' % tx.amount, 'currency': 'USD', 'status': 'paid',
               'coin': 'USDC', 'network': 'Base', 'tx': '0x' + 'ab' * 32}
        with patch.object(type(self.provider), '_blokbay_get_payment', return_value=api):
            tx._handle_notification_data('blokbay', {'reference': tx.reference})

    def test_calendar(self):
        self.assertEqual(schedule.add_period(date(2027, 1, 31), 'month', 31), date(2027, 2, 28))
        self.assertEqual(schedule.add_period(date(2027, 2, 28), 'month', 31), date(2027, 3, 31))
        self.assertEqual(schedule.add_period(date(2028, 2, 29), 'year', 29), date(2029, 2, 28))
        self.assertEqual(schedule.add_period(date(2027, 12, 30), 'week'), date(2028, 1, 6))
        cfg = {'invoice_days': 3, 'reminder_days': '0,3', 'grace_days': 7, 'expire_days': 14}
        sub = {'status': 'active', 'next': date(2027, 3, 10), 'payments': 1}
        self.assertEqual(schedule.decide(sub, date(2027, 3, 6), cfg)['action'], 'none')
        self.assertEqual(schedule.decide(sub, date(2027, 3, 7), cfg)['action'], 'invoice')
        sub['renewal'] = True
        self.assertEqual(schedule.decide(sub, date(2027, 3, 14), cfg), {'action': 'remind', 'mark': [0, 3]})
        sub['reminders'] = [0, 3]
        self.assertEqual(schedule.decide(sub, date(2027, 3, 17), cfg)['action'], 'suspend')
        self.assertEqual(schedule.after_payment({'status': 'suspended', 'next': date(2027, 3, 10), 'period': 'month', 'payments': 1}, date(2027, 3, 20))['next'], date(2027, 4, 20))

    def test_full_cycle_invoice(self):
        order = self._order()
        sub = order.blokbay_subscription_ids
        self.assertEqual(len(sub), 1)
        self.assertEqual((sub.state, sub.payments, sub.next_date, sub.anchor), ('active', 1, date(2027, 2, 28), 31))
        # a renewal order never starts a new subscription; confirming twice does not duplicate
        order._blokbay_create_subscriptions()
        self.assertEqual(len(order.blokbay_subscription_ids), 1)
        self.assertEqual(sub._run_one(date(2027, 2, 24)), 'none')
        self.assertEqual(sub._run_one(date(2027, 2, 25)), 'invoice')
        inv = sub.renewal_move_id
        self.assertEqual((inv.state, inv.amount_total, inv.partner_id), ('posted', 50.0, self.customer))
        msg = sub.message_ids.filtered(lambda m: self.customer in m.partner_ids)[:1]
        self.assertIn('/my/crypto-subscriptions/%s/pay?access_token=' % sub.id, msg.body)
        tx1, url1, call = self._pay(sub)
        self.assertEqual((call[0], call[1], call[2]['amount'], call[2]['currency']), ('POST', '/api/v1/payments', '50.00', 'USD'))
        self.assertEqual(tx1.invoice_ids, inv)
        self.assertTrue(url1.startswith('https://blokbay.com/pay/gp_'))
        # every click: a new transaction and a new Blokbay payment (an expired page never blocks the customer)
        tx2, url2, _c = self._pay(sub)
        self.assertNotEqual(tx1.reference, tx2.reference)
        self.assertNotEqual(url1, url2)
        self._paid(tx2)
        self.assertEqual(tx2.state, 'done')
        self.assertEqual((sub.payments, sub.next_date, sub.renewal_move_id.id, sub.state), (2, date(2027, 3, 31), False, 'active'))
        # the old transaction paid later changes nothing more
        self._paid(tx1)
        self.assertEqual(sub.payments, 2)

    def test_reminders_suspend_expire(self):
        sub = self._order().blokbay_subscription_ids
        sub._run_one(date(2027, 2, 25))
        inv = sub.renewal_move_id
        self.assertEqual(sub._run_one(date(2027, 2, 28)), 'remind')
        self.assertEqual(sub._run_one(date(2027, 3, 1)), 'none')
        self.assertEqual(sub._run_one(date(2027, 3, 3)), 'remind')
        self.assertEqual(sub.reminders, '0,3')
        self.assertEqual(sub._run_one(date(2027, 3, 7)), 'suspend')
        self.assertEqual((sub.state, sub.suspended_date), ('suspended', date(2027, 3, 7)))
        self.assertEqual(sub._run_one(date(2027, 3, 20)), 'none')
        self.assertEqual(sub._run_one(date(2027, 3, 21)), 'expire')
        self.assertEqual((sub.state, inv.state), ('expired', 'cancel'))
        with self.assertRaises(Exception):
            sub._blokbay_start_payment()

    def test_suspended_then_paid(self):
        sub = self._order().blokbay_subscription_ids
        sub._run_one(date(2027, 2, 25))
        sub._run_one(date(2027, 3, 7))
        self.assertEqual(sub.state, 'suspended')
        tx, _u, _c = self._pay(sub)
        with patch('odoo.fields.Date.context_today', return_value=date(2027, 3, 9)):
            self._paid(tx)
        self.assertEqual((sub.state, sub.next_date, sub.payments), ('active', date(2027, 4, 9), 2))

    def test_customer_cancel_and_length(self):
        sub = self._order().blokbay_subscription_ids
        sub._run_one(date(2027, 2, 25))
        inv = sub.renewal_move_id
        sub.action_customer_cancel(today=date(2027, 2, 26))
        self.assertEqual((sub.state, inv.state), ('pending_cancel', 'cancel'))
        self.assertEqual(sub._run_one(date(2027, 2, 27)), 'none')
        self.assertEqual(sub._run_one(date(2027, 2, 28)), 'cancel')
        self.assertEqual(sub.state, 'cancelled')
        tmpl2 = self.tmpl.copy({'name': 'Two months', 'blokbay_sub_length': 2, 'blokbay_sub_period': 'week'})
        sub2 = self._order(tmpl2, day=date(2027, 1, 1)).blokbay_subscription_ids
        self.assertEqual(sub2.next_date, date(2027, 1, 8))
        sub2._run_one(date(2027, 1, 5))
        tx, _u, _c = self._pay(sub2)
        self._paid(tx)
        self.assertEqual(sub2.payments, 2)
        self.assertEqual(sub2._run_one(date(2027, 1, 14)), 'none')
        self.assertEqual(sub2._run_one(date(2027, 1, 15)), 'end')
        self.assertEqual(sub2.state, 'done')

    def test_renewal_order_and_manual_payment(self):
        self.env.company.blokbay_sub_document = 'order'
        sub = self._order().blokbay_subscription_ids
        sub._run_one(date(2027, 2, 25))
        so = sub.renewal_order_id
        self.assertTrue(so)
        self.assertEqual((so.state, so.amount_total, so.blokbay_subscription_id), ('draft', 50.0, sub))
        self.assertFalse(so.blokbay_subscription_ids, "a renewal order does not start a new subscription")
        tx, _u, _c = self._pay(sub)
        self.assertEqual(tx.sale_order_ids, so)
        self._paid(tx)
        self.assertEqual((sub.payments, sub.renewal_order_id.id), (2, False))
        # renewal paid another way (invoice registered by hand): counted at the next daily run
        self.env.company.blokbay_sub_document = 'invoice'
        sub._run_one(date(2027, 3, 28))
        inv = sub.renewal_move_id
        self.env['account.payment.register'].with_context(active_model='account.move', active_ids=inv.ids).create({})._create_payments()
        self.assertIn(inv.payment_state, ('paid', 'in_payment'))
        sub._run_one(date(2027, 3, 29))
        self.assertEqual((sub.payments, sub.next_date), (3, date(2027, 4, 30)))

    def test_confirmed_order_not_paid(self):
        """ A renewal order confirmed without payment (by hand or by signature) is not a payment: the period does not move. """
        self.env.company.blokbay_sub_document = 'order'
        sub = self._order().blokbay_subscription_ids
        sub._run_one(date(2027, 2, 25))
        so = sub.renewal_order_id
        self.assertTrue(so.require_payment)
        self.assertFalse(so.require_signature)
        so.action_confirm()
        self.assertEqual(so.state, 'sale')
        sub._run_one(date(2027, 2, 26))
        self.assertEqual((sub.payments, sub.renewal_order_id), (1, so))
        self.assertEqual(sub._open_renewal(), so, "a confirmed but unpaid order can still be paid")
        tx, _u, _c = self._pay(sub)
        self._paid(tx)
        self.assertEqual((sub.payments, sub.renewal_order_id.id), (2, False))
        self.env.company.blokbay_sub_document = 'invoice'

    def test_portal_access(self):
        sub = self._order().blokbay_subscription_ids
        url = sub._pay_url()
        self.assertIn('access_token=' + sub.access_token, url)
        other = self.env['res.partner'].create({'name': 'Other'})
        portal_user = self.env['res.users'].create({'name': 'P', 'login': 'odx_portal', 'partner_id': other.id, 'groups_id': [(6, 0, [self.env.ref('base.group_portal').id])]})
        self.assertFalse(self.env['blokbay.subscription'].with_user(portal_user).search([]))

    def test_status_panel_and_coin_note(self):
        """ The status of the account is shown (no key, no connection of its own) and the coins follow the Blokbay account. """
        provider = self.provider
        provider.write({'state': 'disabled', 'blokbay_secret_key': False})
        html = self.env.company.blokbay_sub_status_html
        self.assertIn('id="blokbay-connect-shared"', html)
        self.assertNotIn('id="blokbay-status"', html)
        self.assertNotIn('blokbay-connect-button', html)
        action = self.env.company.action_blokbay_open_provider()
        self.assertEqual((action['res_model'], action['res_id']), ('payment.provider', provider.id))
        provider.blokbay_coins = '["USDC", "USDT", "ETH"]'
        sub = self.env['blokbay.subscription'].new({})
        self.assertIn('(USDT, USDC, ETH)', sub._portal_coin_note())
