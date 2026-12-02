# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from . import schedule


class ResCompany(models.Model):
    _inherit = 'res.company'

    blokbay_sub_document = fields.Selection(
        [('invoice', "Invoice"), ('order', "Sales order")], string="Renewal Document", default='invoice', required=True,
        help="Document created for each renewal; the customer pays it with the Pay now link.")
    blokbay_sub_invoice_days = fields.Integer(string="Create the Renewal (days before)", default=3)
    blokbay_sub_reminder_days = fields.Char(string="Reminders (days after the due date)", default='0,3',
                                            help="Comma-separated, for example 0,3. Only days before the suspension count.")
    blokbay_sub_grace_days = fields.Integer(string="Suspend after (days)", default=7, help="Days after the due date.")
    blokbay_sub_expire_days = fields.Integer(string="Expire after (days)", default=14, help="Days after the suspension.")

    @api.constrains('blokbay_sub_invoice_days', 'blokbay_sub_grace_days', 'blokbay_sub_expire_days', 'blokbay_sub_reminder_days')
    def _check_blokbay_sub(self):
        for c in self:
            if any(not 0 <= v <= 365 for v in (c.blokbay_sub_invoice_days, c.blokbay_sub_grace_days, c.blokbay_sub_expire_days)):
                raise ValidationError(_("Days must be between 0 and 365."))
            raw = [x.strip() for x in (c.blokbay_sub_reminder_days or '').split(',') if x.strip()]
            if any(not x.isdigit() for x in raw):
                raise ValidationError(_("Reminders: whole numbers separated by commas, for example 0,3."))

    def action_blokbay_sub_settings(self):
        return {
            'type': 'ir.actions.act_window', 'res_model': 'res.company', 'res_id': self.env.company.id, 'view_mode': 'form',
            'views': [(self.env.ref('payment_blokbay_subscription.res_company_blokbay_sub_form').id, 'form')], 'target': 'current',
            'name': _("Crypto Subscription Settings"),
        }

    def _blokbay_sub_reminder_list(self):
        return schedule.days_list(self.blokbay_sub_reminder_days or '', self.blokbay_sub_grace_days)
