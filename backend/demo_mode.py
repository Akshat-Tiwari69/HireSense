"""
Public demo mode.

DEMO_MODE=true turns a deployment into a shareable sandbox: visitors can sign in
as a seeded demo account per role, and outgoing email is recorded in email_logs
instead of being delivered. Never enable it on a deployment holding real
candidate data — every visitor gets staff access to whatever is in the database.
"""

import os

# Seeded by database/seed_demo.py. Visitors pick a role; the password is never used.
DEMO_ACCOUNTS = {
    'admin': 'demo.admin@hiresense.demo',
    'interviewer': 'demo.interviewer@hiresense.demo',
    'proctor': 'demo.proctor@hiresense.demo',
    # Works in one sector (see STAFF_SECTORS in the seeder): its roles and candidates.
    'recruiter': 'demo.recruiter@hiresense.demo',
}


DEMO_EMAIL_DOMAIN = '@hiresense.demo'
HIDDEN_IN_DEMO = 'Hidden in the demo'

# The sectors that database/schema_postgres.sql creates. The nightly demo reset
# removes every other sector, and needs these to stay as they are.
DEMO_SECTORS = (
    'Engineering', 'Sales', 'Marketing', 'Human Resources', 'Finance', 'Operations',
    'Design', 'Data Science',
)


def demo_mode_enabled():
    return os.environ.get('DEMO_MODE', '').strip().lower() == 'true'


def shown_ip_address(ip_address):
    """An IP address as staff may see it: every demo visitor is staff, so none there."""
    return HIDDEN_IN_DEMO if ip_address and demo_mode_enabled() else ip_address


def shown_staff_email(email):
    """A staff email as staff may see it; the demo shows only its own accounts."""
    if email and demo_mode_enabled() and not email.lower().endswith(DEMO_EMAIL_DOMAIN):
        return HIDDEN_IN_DEMO
    return email
