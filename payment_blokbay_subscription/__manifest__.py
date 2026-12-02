# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
{
    'name': "Crypto Subscriptions",
    'version': '17.0.1.1.0',
    'category': 'Sales/Sales',
    'summary': "Blokbay crypto subscriptions (USDT, USDC): weekly, monthly or yearly renewals paid in crypto with a Pay now link, reminders, grace period and customer portal. No automatic charges, funds go straight to your wallet.",
    'description': " ",
    'author': "Blokbay",
    'website': "https://blokbay.com",
    'support': "mail@blokbay.com",
    'depends': ['payment_blokbay', 'sale'],
    'data': [
        'security/ir.model.access.csv',
        'security/security.xml',
        'data/data.xml',
        'views/subscription_views.xml',
        'views/product_template_views.xml',
        'views/portal_templates.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
    'license': 'LGPL-3',
}
