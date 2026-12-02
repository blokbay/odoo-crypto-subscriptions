# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Renewal calendar of the crypto subscriptions (no Odoo import: tested on its own).

Same rules as the Blokbay Crypto Subscriptions plugins for WordPress and PrestaShop, with dates instead of timestamps:
- a month or a year keeps the day of the first payment (the anchor); in shorter months the last day is used
  (31 January -> 28/29 February -> 31 March);
- the renewal document is created `invoice_days` before the due date, reminders go out `reminder_days` after it,
  the subscription is suspended `grace_days` after the due date and expires `expire_days` after the suspension;
- a payment of a suspended subscription starts a new period from the payment (or from the due date if later).
"""
import calendar
from datetime import date, timedelta

PERIODS = ('week', 'month', 'year')
LIVE = ('active', 'suspended', 'pending_cancel')
DEFAULTS = {'invoice_days': 3, 'reminder_days': [0, 3], 'grace_days': 7, 'expire_days': 14}


def period_of(value):
    return value if value in PERIODS else 'month'


def add_period(day, period, anchor=0):
    period = period_of(period)
    if period == 'week':
        return day + timedelta(days=7)
    anchor = anchor if 1 <= (anchor or 0) <= 31 else day.day
    y, m = day.year, day.month
    if period == 'year':
        y += 1
    else:
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return date(y, m, min(anchor, calendar.monthrange(y, m)[1]))


def days_list(value, maximum):
    items = value if isinstance(value, (list, tuple)) else str(value or '').split(',')
    out = set()
    for v in items:
        v = str(v).strip()
        if v.isdigit() and int(v) < int(maximum):
            out.add(int(v))
    return sorted(out)


def config(cfg):
    out = dict(DEFAULTS)
    for k in ('invoice_days', 'grace_days', 'expire_days'):
        v = (cfg or {}).get(k)
        if isinstance(v, int) or (isinstance(v, str) and v.strip().isdigit()):
            out[k] = max(0, min(365, int(v)))
    if (cfg or {}).get('reminder_days') is not None:
        out['reminder_days'] = days_list(cfg['reminder_days'], out['grace_days'])
    return out


def start(paid, period):
    return {'next': add_period(paid, period, paid.day), 'anchor': paid.day, 'payments': 1}


def after_payment(sub, paid):
    period = period_of(sub.get('period'))
    if sub.get('status') == 'suspended':
        base = max(paid, sub['next'])
        anchor = base.day
    else:
        base = sub['next']
        anchor = sub.get('anchor') or base.day
    return {'next': add_period(base, period, anchor), 'anchor': anchor, 'payments': int(sub.get('payments') or 0) + 1}


def all_paid(sub):
    length = int(sub.get('length') or 0)
    return length > 0 and int(sub.get('payments') or 0) >= length


def decide(sub, today, cfg):
    """What the daily job does with one subscription: none, invoice, remind (with the days to mark), suspend, expire, end, cancel."""
    cfg = config(cfg)
    status = sub.get('status') or ''
    nxt = sub.get('next')
    none = {'action': 'none'}
    if status == 'pending_cancel':
        return {'action': 'cancel'} if nxt and today >= nxt else none
    if status == 'suspended':
        since = sub.get('suspended') or today
        return {'action': 'expire'} if today >= since + timedelta(days=cfg['expire_days']) else none
    if status != 'active' or not nxt:
        return none
    if all_paid(sub):
        return {'action': 'end'} if today >= nxt else none
    if not sub.get('renewal'):
        return {'action': 'invoice'} if today >= nxt - timedelta(days=cfg['invoice_days']) else none
    if today >= nxt + timedelta(days=cfg['grace_days']):
        return {'action': 'suspend'}
    sent = set(int(x) for x in (sub.get('reminders') or []))
    due = [d for d in cfg['reminder_days'] if today >= nxt + timedelta(days=d) and d not in sent]
    # After a pause of the job several reminders may be due: one email only, all of them marked as sent.
    return {'action': 'remind', 'mark': due} if due else none


def status_after_cancel(sub, today):
    status = sub.get('status') or ''
    if status == 'suspended':
        return 'cancelled'
    if status != 'active':
        return ''
    return 'pending_cancel' if sub.get('next') and today < sub['next'] else 'cancelled'
