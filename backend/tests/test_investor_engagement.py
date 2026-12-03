from datetime import datetime, timedelta, timezone

from app.libs.investor_engagement import _content, MAX_MESSAGES, FOLLOW_UP_DAYS


def test_reminder_cadence_is_capped_and_spaced():
    assert MAX_MESSAGES == 3
    assert FOLLOW_UP_DAYS[0] >= 7
    assert FOLLOW_UP_DAYS[1] >= FOLLOW_UP_DAYS[0]


def test_expired_invitation_uses_recovery_instead_of_dead_token():
    invite = {'token': 'private-token', 'expires_at': datetime.now(timezone.utc)-timedelta(days=1)}
    subject, html = _content('invitation', 'Investor One', invite, [], 'investor@example.com')
    assert subject == 'Your Citizen invitation'
    assert 'Request a fresh invitation' in html
    assert 'private-token' not in html
    assert 'forgot-password?email=investor%40example.com' in html


def test_active_invitation_and_profile_have_distinct_actions():
    invite = {'token': 'private-token', 'expires_at': datetime.now(timezone.utc)+timedelta(days=7)}
    _, invitation = _content('invitation', 'Investor One', invite, [], 'investor@example.com')
    _, profile = _content('profile', 'Investor One', None, ['phone'], 'investor@example.com')
    assert 'Review invitation' in invitation
    assert 'private-token' in invitation
    assert 'Update my profile' in profile
    assert 'phone' in profile
