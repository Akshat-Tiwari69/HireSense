import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { Tabs } from '../../ui/tabs';
import AuditLogTab from './AuditLogTab';
import EmailLogsTab from './EmailLogsTab';

describe('admin log tabs', () => {
  it('displays each email delivery status without rewriting it', () => {
    const emailLogs = ['sent', 'failed', 'bounced'].map((status, index) => ({
      id: index + 1,
      sent_at: '2026-07-16T10:00:00Z',
      recipient_name: 'Candidate',
      recipient_email: `candidate${index}@example.com`,
      email_type: 'assessment_invitation',
      subject: 'Your assessment',
      status,
    }));

    render(
      <Tabs value="email-logs">
        <EmailLogsTab emailLogs={emailLogs} />
      </Tabs>,
    );

    expect(screen.getByText('sent')).toBeInTheDocument();
    expect(screen.getByText('failed')).toBeInTheDocument();
    expect(screen.getByText('bounced')).toBeInTheDocument();
    expect(screen.queryByText('completed')).not.toBeInTheDocument();
  });

  it('describes only the actions captured by the audit endpoint', () => {
    render(
      <Tabs value="audit-log">
        <AuditLogTab auditLogs={[]} />
      </Tabs>,
    );

    expect(screen.getByText('Review recorded staff actions and assessment events.')).toBeInTheDocument();
  });

  it('names the candidate as the actor of a rules acceptance', () => {
    render(
      <Tabs value="audit-log">
        <AuditLogTab
          auditLogs={[
            {
              id: 1,
              created_at: '2026-12-14T04:32:00Z',
              user_email: null,
              action: 'accept_assessment_rules',
              entity_type: 'assessment',
              entity_id: 99,
              details: { actor: 'candidate', rules_version: '2026-12-14' },
            },
            {
              id: 2,
              created_at: '2026-12-14T05:00:00Z',
              user_email: null,
              action: 'void_assessment',
              entity_type: 'assessment',
              entity_id: 98,
              details: { reason: 'no questions were assigned before it was abandoned' },
            },
          ]}
        />
      </Tabs>,
    );

    expect(screen.getByText('Candidate')).toBeInTheDocument();
    expect(screen.getByText('accept assessment rules')).toBeInTheDocument();
    expect(screen.getByText('System')).toBeInTheDocument();
  });
});
