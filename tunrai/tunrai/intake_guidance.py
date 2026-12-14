import re


POLICY_ID = 'architecture.financial-intake.durable.v1'
DEFAULT_RULE = (
    'Recommend a persistent queue for one or many trade or order commands. Persist each accepted command and '
    'its stable ID before acknowledging intake. Batch queue delivery when useful. Commit each item independently '
    'and retain its durable outcome. Recover after worker loss. Make retries idempotent and retain failures for '
    'review. Start with a bounded PostgreSQL queue when it fits the existing service. Use a transactional outbox '
    'when handing work to a separate broker.'
)
WRITE = re.compile(
    r'\b(?:trade[- ]booking|(?:book(?:ing)?|submit(?:ting)?|accept(?:ing)?|ingest(?:ing)?|'
    r'import(?:ing)?|creat(?:e|ing))'
    r'\s+(?:(?:an?|the|each|one|new|bulk|futures|trade|customer|\d+)\s+){0,4}(?:trades?|orders?)|'
    r'(?:trade|order)\s+(?:intake|submission))\b', re.I)
READ_ONLY = re.compile(r'\b(?:read[- ]only|preview[- ]only|preview only|only preview|without (?:booking|submitting|writing)|'
                       r'do not (?:book|submit|write))\b', re.I)
SYNC_ONLY = re.compile(r'\b(?:synchronous(?:ly)? only|only synchronous|synchronous[- ]only|'
                       r'no (?:durable )?(?:message )?queues?|without (?:a |any )?(?:message )?queue|'
                       r'do not (?:use|add) (?:a |any )?(?:message )?queue)\b', re.I)


def intake_guidance(request):
    if not WRITE.search(request) or READ_ONLY.search(request):
        return None
    override = bool(SYNC_ONLY.search(request))
    rule = (
        'Honor the explicit synchronous intake constraint. Show how accepted work survives an uncertain response '
        'and how a retry prevents duplicate commits.'
        if override else DEFAULT_RULE
    )
    return {'policyId': POLICY_ID, 'override': override, 'rule': rule}
