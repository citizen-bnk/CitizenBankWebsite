"""Email active Super Admins when a subscription is submitted or fully paid."""
from html import escape
import logging
import re

from app.libs.email_brand import button, render_email
from app.libs.email_queue import enqueue_email
from app.libs.url_helpers import get_frontend_path

logger = logging.getLogger(__name__)


async def notify_subscription_super_admins(conn, *, subscription_id, investor_name,
                                           share_class, num_shares, total_amount,
                                           event='submitted', currency='ZAR'):
    """Queue one message per distinct active Super Admin email in the caller's transaction."""
    if event not in {'submitted', 'paid'}:
        raise ValueError('Unsupported subscription notification event')
    recipients = await conn.fetch('''
        SELECT DISTINCT ON (lower(trim(u.email))) u.user_id, trim(u.email) AS email, u.full_name
        FROM user_profiles u JOIN user_roles ur ON ur.user_id=u.user_id
        JOIN roles r ON r.id=ur.role_id
        WHERE r.role_name='super_admin' AND u.status='active' AND nullif(trim(u.email),'') IS NOT NULL
        ORDER BY lower(trim(u.email)), u.user_id
    ''')
    title = 'Share subscription completed' if event == 'paid' else 'New share subscription submitted'
    status = 'Payment has been recorded in full.' if event == 'paid' else 'The subscription has been submitted. Review its payment status in the back office.'
    url = get_frontend_path('/back-office-admin-subscriptions')
    action = button('Open subscriptions', url) if url.startswith('https://') else f'<a href="{escape(url, quote=True)}">Open subscriptions</a>'
    content = (f'<p>{status}</p><p><strong>Investor</strong> {escape(str(investor_name or "Investor"))}<br>'
               f'<strong>Subscription</strong> {escape(str(subscription_id))}<br>'
               f'<strong>Share class</strong> {escape(str(share_class or "Not specified"))}<br>'
               f'<strong>Quantity</strong> {int(num_shares or 0):,}<br>'
               f'<strong>Subscription value</strong> {escape(str(currency))} {float(total_amount or 0):,.2f}</p>'
               f'<p>{action}</p>')
    body = render_email(title, content)
    count = 0
    for recipient in recipients:
        email = recipient['email']
        if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
            continue
        await enqueue_email(email, recipient['full_name'] or 'Super Admin', subject=title,
            body_html=body, recipient_id=recipient['user_id'], created_by='subscription_notifications',
            priority='high', conn=conn, communication_scope='general',
            dedupe_key=f'subscription-admin:{subscription_id}:{event}:{email.casefold()}')
        count += 1
    if not count:
        logger.warning('No active Super Admin email available for subscription %s', subscription_id)
    return count
