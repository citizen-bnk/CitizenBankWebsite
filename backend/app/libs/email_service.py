"""
Centralized email service using Resend API.
Replaces runtime.notify.email for production email delivery.
"""

import resend
import httpx
from app import runtime
from typing import Dict, Any
from app.libs.email_config import get_sender, format_sender
import os

# Configure Resend
resend.api_key = os.environ.get("RESEND_API_KEY")

# Default sender email (backward compatibility)
DEFAULT_FROM_EMAIL = "noreply@citizenbank.co.ls"


async def send_email(
    to: str,
    subject: str,
    content_html: str,
    content_text: str = "",
    from_email: str | None = None,
    from_name: str | None = None,
    sender_type: str = "noreply",
    reply_to: str | None = None,
    idempotency_key: str | None = None,
    preserve_rendered: bool = False
) -> Dict[str, Any]:
    """
    Send email using Resend API.
    
    Args:
        to: Recipient email address
        subject: Email subject
        content_html: HTML content of the email
        content_text: Plain text content (optional)
        from_email: Sender email (overrides sender_type)
        from_name: Sender name (overrides sender_type)
        sender_type: Type of sender (noreply, invitations, documents, admin, shares, verification)
        reply_to: Reply-to email address (optional)
    
    Returns:
        Dict with email sending result from Resend
    
    Raises:
        Exception if email sending fails
    """
    from app.libs.email_brand import brand_outgoing,plain_email
    if not preserve_rendered:
        content_html=brand_outgoing(subject,content_html)
    content_text=content_text or plain_email(content_html)
    if os.environ.get('CITIZEN_INVITATION_EMAIL_SECRET'):
        async with httpx.AsyncClient(timeout=16) as client:
            response = await client.post(
                'https://ai.citizenbank.co.ls/api/internal/invitation-email',
                headers={'Authorization': 'Bearer ' + os.environ['CITIZEN_INVITATION_EMAIL_SECRET'],
                         **({'x-citizen-email-key':idempotency_key} if idempotency_key else {})},
                json={'to': to, 'subject': subject, 'html': content_html, 'text': content_text},
            )
            response.raise_for_status()
            return {'success': True, 'message_id': response.json()['id']}
    try:
        # Get sender configuration
        if from_email and from_name:
            # Use provided email and name
            sender = f"{from_name} <{from_email}>"
        elif from_email:
            # Use provided email with default name
            sender_config = get_sender(sender_type)
            sender = f"{sender_config['name']} <{from_email}>"
        else:
            # Use configured sender type
            sender = format_sender(sender_type)
        from app.libs.email_brand import brand_outgoing,plain_email
        content_html=brand_outgoing(subject,content_html)
        content_text=content_text or plain_email(content_html)
        
        params = {
            "from": sender,
            "to": [to],
            "subject": subject,
            "html": content_html,
        }
        
        # Add optional text content
        if content_text:
            params["text"] = content_text
        
        # Add optional reply-to
        if reply_to:
            params["reply_to"] = [reply_to]
        
        async with httpx.AsyncClient(timeout=16) as client:
            response=await client.post('https://api.resend.com/emails',json=params,
                headers={'Authorization':'Bearer '+os.environ.get('RESEND_API_KEY',''),
                         **({'Idempotency-Key':idempotency_key} if idempotency_key else {})})
            response.raise_for_status()
            result=response.json()
        return {
            "success": True,
            "message_id": result.get("id"),
            "sender": sender
        }
    except Exception as e:
        raise RuntimeError("Email delivery is unavailable; retry from the saved record.") from None


async def send_bulk_email(
    recipients: list[str],
    subject: str,
    content_html: str,
    content_text: str = "",
    sender_type: str = "noreply",
    idempotency_key: str | None = None
) -> Dict[str, Any]:
    """
    Send email to multiple recipients using Resend batch API.
    
    Args:
        recipients: List of recipient email addresses
        subject: Email subject
        content_html: HTML content
        content_text: Plain text content (optional)
        sender_type: Type of sender
    
    Returns:
        Dict with batch sending results
    """
    try:
        sender = format_sender(sender_type)
        
        params = {
            "from": sender,
            "to": recipients,
            "subject": subject,
            "html": content_html,
        }
        
        if content_text:
            params["text"] = content_text
        
        async with httpx.AsyncClient(timeout=16) as client:
            response=await client.post('https://api.resend.com/emails',json=params,
                headers={'Authorization':'Bearer '+os.environ.get('RESEND_API_KEY',''),
                         **({'Idempotency-Key':idempotency_key} if idempotency_key else {})})
            response.raise_for_status()
            result=response.json()
        
        print(f"✅ Bulk email sent via Resend to {len(recipients)} recipients")
        return result
        
    except Exception as e:
        print(f"❌ Resend bulk email failed: {str(e)}")
        raise Exception(f"Failed to send bulk email: {str(e)}")
