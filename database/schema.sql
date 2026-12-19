-- MarketMind AI. Read from top to bottom. Each REFERENCES clause is a relationship.
PRAGMA foreign_keys = ON;

CREATE TABLE campaigns (
    campaign_id TEXT PRIMARY KEY NOT NULL,
    client TEXT NOT NULL,
    goal TEXT NOT NULL,
    audience_and_goal TEXT NOT NULL,
    primary_metric TEXT NOT NULL,
    qualifying_outcome TEXT NOT NULL,
    total_budget_usd REAL NOT NULL CHECK(total_budget_usd >= 0),
    deadline_rule TEXT NOT NULL
);

CREATE TABLE marketing_requests (
    case_id TEXT PRIMARY KEY NOT NULL,
    campaign_id TEXT NOT NULL REFERENCES campaigns(campaign_id),
    question TEXT NOT NULL,
    as_of TEXT NOT NULL,
    decision_deadline TEXT NOT NULL,
    budget_usd REAL NOT NULL CHECK(budget_usd >= 0),
    objective TEXT NOT NULL,
    success_event TEXT NOT NULL,
    outcome_value_usd REAL,
    incentive_cost_usd REAL,
    secondary_metric TEXT NOT NULL,
    secondary_operator TEXT NOT NULL CHECK(secondary_operator IN ('<=','>=')),
    secondary_limit_pct REAL NOT NULL CHECK(secondary_limit_pct BETWEEN 0 AND 100),
    request_set TEXT NOT NULL CHECK(request_set IN ('scored','sample')),
    review_reason TEXT
);

CREATE TABLE ads (
    ad_id TEXT PRIMARY KEY NOT NULL,
    campaign_id TEXT NOT NULL REFERENCES campaigns(campaign_id),
    brand TEXT NOT NULL,
    ad_source TEXT NOT NULL CHECK(ad_source IN ('campaign','peer')),
    ad_copy TEXT,
    cta TEXT
);

CREATE TABLE case_scopes (
    scope_id TEXT PRIMARY KEY NOT NULL,
    case_id TEXT REFERENCES marketing_requests(case_id),
    country TEXT NOT NULL,
    region TEXT,
    audience TEXT NOT NULL,
    platform TEXT NOT NULL,
    channel TEXT NOT NULL,
    device TEXT,
    os TEXT,
    language TEXT,
    age_band TEXT,
    eligible INTEGER CHECK(eligible IN (0,1)),
    max_spend_usd REAL CHECK(max_spend_usd >= 0),
    CHECK((case_id IS NOT NULL AND eligible IS NOT NULL)
          OR (case_id IS NULL AND eligible IS NULL AND max_spend_usd IS NULL))
);

CREATE TABLE delivery_report (
    delivery_id TEXT PRIMARY KEY NOT NULL,
    scope_id TEXT NOT NULL REFERENCES case_scopes(scope_id),
    ad_id TEXT NOT NULL REFERENCES ads(ad_id),
    delivery_date TEXT NOT NULL,
    spend_usd REAL NOT NULL CHECK(spend_usd >= 0),
    impressions INTEGER NOT NULL CHECK(impressions >= 0),
    clicks INTEGER NOT NULL CHECK(clicks >= 0),
    interactions INTEGER CHECK(interactions >= 0)
);

CREATE TABLE ad_limits (
    limit_id TEXT PRIMARY KEY NOT NULL,
    scope_id TEXT NOT NULL REFERENCES case_scopes(scope_id),
    ad_id TEXT NOT NULL REFERENCES ads(ad_id),
    max_spend_usd REAL CHECK(max_spend_usd >= 0),
    remaining_capacity INTEGER CHECK(remaining_capacity >= 0),
    effective_on TEXT NOT NULL,
    reported_on TEXT NOT NULL,
    reason TEXT NOT NULL,
    CHECK(max_spend_usd IS NOT NULL OR remaining_capacity IS NOT NULL)
);

CREATE TABLE outcome_reports (
    report_id TEXT PRIMARY KEY NOT NULL,
    delivery_id TEXT NOT NULL REFERENCES delivery_report(delivery_id),
    event TEXT NOT NULL,
    stage TEXT NOT NULL CHECK(stage IN ('funnel','outcome')),
    count INTEGER CHECK(count >= 0),
    reported_on TEXT NOT NULL,
    settles_on TEXT,
    measurement_definition TEXT,
    UNIQUE(delivery_id,event,reported_on),
    CHECK(settles_on IS NULL OR (count IS NULL AND settles_on >= reported_on))
);

CREATE TABLE secondary_reports (
    report_id TEXT PRIMARY KEY NOT NULL,
    delivery_id TEXT NOT NULL REFERENCES delivery_report(delivery_id),
    metric TEXT NOT NULL,
    numerator INTEGER CHECK(numerator BETWEEN 0 AND denominator),
    denominator INTEGER CHECK(denominator >= 0),
    window_days INTEGER NOT NULL CHECK(window_days >= 0),
    reported_on TEXT NOT NULL,
    settles_on TEXT,
    UNIQUE(delivery_id,metric,reported_on),
    CHECK(numerator IS NULL OR denominator IS NOT NULL),
    CHECK(settles_on IS NULL OR (numerator IS NULL AND settles_on >= reported_on))
);

-- Example answers are kept separate from the inputs used for planning.
CREATE TABLE campaign_outputs (
    case_id TEXT PRIMARY KEY NOT NULL REFERENCES marketing_requests(case_id),
    allocations_json TEXT NOT NULL CHECK(json_type(allocations_json)='array'),
    unallocated_budget_usd REAL NOT NULL CHECK(unallocated_budget_usd >= 0),
    rationale TEXT NOT NULL
);

CREATE INDEX requests_by_campaign ON marketing_requests(campaign_id);
CREATE INDEX ads_by_campaign ON ads(campaign_id);
CREATE INDEX scopes_by_request ON case_scopes(case_id);
CREATE INDEX runs_by_scope ON delivery_report(scope_id);
CREATE INDEX runs_by_ad ON delivery_report(ad_id);
CREATE INDEX limits_by_placement ON ad_limits(scope_id, ad_id, effective_on, reported_on);

-- A view is a saved query. These candidate requests still need individual checks.
CREATE VIEW budget_requests AS
SELECT r.case_id, c.client, r.budget_usd, r.objective, r.question, r.as_of,
       r.decision_deadline, r.success_event, r.secondary_metric, r.secondary_operator,
       r.secondary_limit_pct, r.campaign_id
FROM marketing_requests r JOIN campaigns c USING(campaign_id)
WHERE r.request_set = 'scored' AND r.review_reason IS NULL;

-- One row per delivery. Keep pending reports blank. Never join unrelated funnel events.
CREATE VIEW request_performance AS
SELECT r.case_id, c.client, d.ad_id, s.region, s.eligible, a.ad_source,
       d.spend_usd, o.count AS outcomes,
       ROUND(d.spend_usd / NULLIF(o.count,0),2) AS cost_per_outcome_usd,
       ROUND(100.0 * q.numerator / NULLIF(q.denominator,0),2) AS secondary_pct,
       r.secondary_metric, r.secondary_operator, r.secondary_limit_pct,
       s.max_spend_usd AS scope_cap_usd, l.max_spend_usd AS ad_cap_usd,
       l.remaining_capacity, r.as_of, d.delivery_date, o.settles_on AS outcome_due,
       r.review_reason, d.delivery_id, d.scope_id, o.report_id AS outcome_report,
       q.report_id AS secondary_report, l.limit_id
FROM marketing_requests r
JOIN campaigns c USING(campaign_id)
JOIN case_scopes s USING(case_id)
JOIN delivery_report d ON d.scope_id=s.scope_id AND d.delivery_date<=r.as_of
JOIN ads a ON a.ad_id=d.ad_id AND a.campaign_id=r.campaign_id
LEFT JOIN outcome_reports o ON o.report_id=(
    SELECT x.report_id FROM outcome_reports x
    WHERE x.delivery_id=d.delivery_id AND x.event=r.success_event
      AND x.stage='outcome' AND x.reported_on<=r.as_of
    ORDER BY x.reported_on DESC LIMIT 1)
LEFT JOIN secondary_reports q ON q.report_id=(
    SELECT x.report_id FROM secondary_reports x
    WHERE x.delivery_id=d.delivery_id AND x.metric=r.secondary_metric AND x.reported_on<=r.as_of
    ORDER BY x.reported_on DESC LIMIT 1)
LEFT JOIN ad_limits l ON l.limit_id=(
    SELECT x.limit_id FROM ad_limits x
    WHERE x.scope_id=d.scope_id AND x.ad_id=d.ad_id
      AND x.reported_on<=r.as_of AND x.effective_on<=r.as_of
    ORDER BY x.effective_on DESC, x.reported_on DESC, x.limit_id DESC LIMIT 1);
