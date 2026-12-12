"""Dependency-free Reddit PM delivery outcome and reason vocabulary."""

ATTEMPT_ACCEPTED = "accepted"
ATTEMPT_TERMINAL = "terminal"
ATTEMPT_RATE_LIMITED = "rate_limited"
ATTEMPT_TRANSIENT = "transient"
ATTEMPT_INDETERMINATE = "indeterminate"
ATTEMPT_PRE_COMPOSE_AUTH_REJECTED = "pre_compose_auth_rejected"
ATTEMPT_PAYLOAD_REJECTED = "payload_rejected"

ATTEMPT_OUTCOMES = frozenset({
    ATTEMPT_ACCEPTED,
    ATTEMPT_TERMINAL,
    ATTEMPT_RATE_LIMITED,
    ATTEMPT_TRANSIENT,
    ATTEMPT_INDETERMINATE,
    ATTEMPT_PRE_COMPOSE_AUTH_REJECTED,
    ATTEMPT_PAYLOAD_REJECTED,
})

FAILURE_REASONS = frozenset({
    "rate_limit",
    "http_429",
    "reddit_ratelimit",
    "transient",
    "indeterminate",
    "server_error",
    "transport_failure",
    "reddit_api_error",
    "reddit_http_error",
    "reddit_client_error",
    "takeover",
})

DISPATCH_ACCEPTED = "accepted"
DISPATCH_TERMINAL = "terminal"
DISPATCH_DEFERRED = "deferred"
DISPATCH_RETRY_SCHEDULED = "retry_scheduled"
DISPATCH_TAKEOVER = "takeover"
DISPATCH_NO_WORK = "no_work"
DISPATCH_QUARANTINED = "quarantined"
DISPATCH_STALE = "stale"
DISPATCH_VALIDATION_FAILURE = "validation_failure"
DISPATCH_ERROR = "error"
DISPATCH_EXPIRED = "expired"
DISPATCH_RECIPIENT_COOLDOWN = "recipient_cooldown"

DISPATCH_OUTCOMES = frozenset({
    DISPATCH_ACCEPTED,
    DISPATCH_TERMINAL,
    DISPATCH_DEFERRED,
    DISPATCH_RETRY_SCHEDULED,
    DISPATCH_TAKEOVER,
    DISPATCH_NO_WORK,
    DISPATCH_QUARANTINED,
    DISPATCH_STALE,
    DISPATCH_VALIDATION_FAILURE,
    DISPATCH_ERROR,
    DISPATCH_EXPIRED,
    DISPATCH_RECIPIENT_COOLDOWN,
})
