# Fund Holdings V2.1 And Institution Holdings V2.2 Contract

This contract is owned by the SOL integrator. Workers may implement it but must
not rename schemas, tables, API routes, or metric semantics without approval.

## Scope

- Read the legacy warehouse and market cache without modifying either.
- Use `2022-12-31` only as the comparison baseline.
- Publish the formal Q1 research periods from `2023-03-31` through `2026-03-31`.
- Never fetch or admit a period after `2026-03-31` into the formal Q1 warehouse.
- Build a new warehouse atomically as `holdings_q1_v2.duckdb`.

## 2026Q2 Provisional Addendum

The formal Q1 release remains frozen. Q2 is a separate provisional release for
`2026-06-30`; it must not mutate the Q1 database, Q1 data directories, or
`data/runtime/`. Q2 uses `config/q2-provisional.toml`, writes
`data/holdings_q2_provisional.duckdb`, Q2 supplemental data, and
`data/runtime_q2/`, and is published independently.

As of `2026-07-16`, Q2 data is only partially disclosed. A quarterly report
guarantees only the product's top ten holdings. The complete holdings for the
same period are sealed separately from the interim report and are not available
for full-holdings migration before that seal.

Q2 disclosure status is authoritative and must be one of:

| Status | Meaning | Top-10 migration | Full-holdings migration |
| --- | --- | --- | --- |
| `NOT_AVAILABLE` | No current-period disclosure found | No | No |
| `FETCHED_PARTIAL` | Some data fetched, but fund or interface coverage is incomplete | Only confirmed current disclosures | No |
| `QUARTERLY_COMPLETE` | Quarterly window ended, retries completed, and coverage gate passed | Yes | No |
| `INTERIM_COMPLETE` | Interim window ended and complete-holdings coverage gate passed | Yes | Yes |
| `SUPERSEDED` | Replaced by a later valid announcement version | No | No |

Missing funds must remain `NOT_AVAILABLE` or otherwise unresolved; they must
never be converted into an exit, liquidation, or zero-holdings fact. Empty
responses and absent batch rows are not evidence of exit or of a disclosed
empty portfolio.

The package CLI surface for this release is `fetch`, `market-refresh`,
`company-track`, `build`, `audit`, `report`, `export`, and `serve`. The first
three write only Q2 raw/supplemental, market-cache, and company-tracking
artifacts. The remaining commands must receive `--config
config/q2-provisional.toml` for a Q2 run.

Company-side `top10_holders`, `top10_floatholders`, `stk_holdernumber`, and
`stk_holdertrade` are evidence-only verification and tracking inputs. They may
explain or flag a discrepancy, but cannot override fund-provider holdings,
fund disclosure status, or fund transition actions.

The quarterly seal is earliest `2026-07-22`. Only after the quarterly coverage
gate passes may Q2 become `QUARTERLY_COMPLETE`, and that seal authorizes
top-ten migration only. The interim seal is earliest `2026-09-01`. Only after
complete-holdings coverage and multi-source checks pass may Q2 become
`INTERIM_COMPLETE` and authorize full-holdings migration.

## Authority

- Source snapshot: `legacy.research.fund_holding_snapshot_ready`.
- Legacy position-change and trend tables are audit-only and must not feed V2.
- F10 is external verification only. It may populate verification and quality
  metadata, but cannot provide, override, or reconcile the authoritative
  holdings, transitions, capital-flow, or price calculations. The interrupted
  454-target run is excluded.
- For Q2, company-side holder data is also external evidence only; it cannot
  provide or override the authoritative fund holdings or disclosure status.

## Institution V2.2 Sidecar Addendum

Institution V2.2 is an additive sidecar release. It must not rewrite, clone in
place, or mutate the V2.1 Q1 warehouse. The configured Q1 database remains the
authoritative public-fund source and is attached read-only while the sidecar is
built atomically as `holdings_institution_v22_q1.duckdb`.

The sidecar has `institution_schema_version = '2.2.0'` and records the exact
SHA-256 of its V2.1 base database. Existing V2.1 rows keep
`schema_version = '2.1.0'`; they are not relabeled as V2.2. A combined API
response must expose both `base_schema_version` and
`institution_schema_version` instead of presenting the sidecar as a rewritten
fund warehouse.

The formal institution release covers `2023-03-31` through `2026-03-31`, with
`2022-12-31` permitted only as a comparison baseline. Q2 company-holder or fund
data remains isolated under the Q2 provisional contract and cannot enter the
formal institution sidecar.

### Institution Identity Model

Institution identity has five separate grains:

1. capital owner or sponsor;
2. manager;
3. investment vehicle or portfolio;
4. disclosed account or raw holder name;
5. observed position.

Relationships use only the roles `BENEFICIAL_OWNER`, `SPONSOR`, `MANAGER`,
`CUSTODIAN`, `TRUSTEE`, and `NOMINEE`. A disclosed account name may resolve to
several parties in different roles, but only one canonical vehicle may own a
published position. Custodians, trustees, nominees, registration accounts, and
unresolved channels never contribute to institution counts or holdings totals.

Every classified record retains the unmodified raw holder name, normalized
holder name, classifier rule version, effective dates, evidence source,
confidence, and manual-review status. Classification precedence is:

1. exact official registry identifier;
2. exact approved alias with effective dates;
3. deterministic high-precision structural rule;
4. provider type as supporting evidence only;
5. manual verification.

Fuzzy matching cannot publish a classification. It may only create a review
queue entry. Unresolved names remain `UNCLASSIFIED` and are never forced into
the nearest category.

### Institution Classes And Rollups

Canonical top-level classes are:

- `PUBLIC_FUND`;
- `SOCIAL_PENSION`;
- `BANK_INSURANCE`;
- `PRIVATE_FUND`;
- `EMPLOYEE_INTERNAL`;
- `OTHER_PROFESSIONAL`;
- `NOMINEE_CHANNEL`;
- `UNCLASSIFIED`.

Required subtypes include active public fund, index/ETF public fund, national
social-security portfolio, basic-pension portfolio, enterprise annuity,
occupational annuity, bank wealth-management product, bank proprietary or
strategic account, insurance own funds, insurance asset-management product,
private securities fund, private securities FOF, private equity fund, venture
capital fund, employee stock-ownership plan, equity-incentive account,
repurchase account, broker asset-management plan, fund segregated account,
trust plan, QFII/RQFII, sovereign or state investment institution, custodian,
nominee, and unknown.

The UI may roll bank and insurance into one display group, and social security,
basic pension, and annuities into a social-pension display group. The database
must retain their subtypes and must not merge their vehicles.

Published rollup flags are independent booleans, not aliases for the top-level
class:

- `is_external_institution` includes eligible public funds, social-pension
  portfolios, bank wealth-management products, insurance funds, private
  securities funds, broker or fund asset-management products, trusts,
  QFII/RQFII, and sovereign/state investment institutions;
- `is_long_term_capital` includes social security, basic pension, annuities,
  and verified long-duration insurance accounts; bank wealth management is
  false by default;
- `is_active_secondary_market` includes verified active public funds, private
  securities funds, and active broker or fund asset-management products;
- `is_employee_internal_capital` includes employee stock-ownership plans,
  equity-incentive accounts, repurchase accounts, and other issuer-internal
  capital.

The complete release truth table is:

| Subtype | external | long-term | active secondary | employee/internal | count eligible |
| --- | ---: | ---: | ---: | ---: | ---: |
| active public fund | true | false | true | false | true |
| index/ETF public fund | true | false | false | false | true |
| other public fund | true | false | false | false | true |
| national social-security portfolio | true | true | false | false | true |
| basic-pension portfolio | true | true | false | false | true |
| enterprise/occupational annuity or pension product | true | true | false | false | true |
| bank wealth-management product | true | false | false | false | true |
| bank proprietary or strategic account | true | false | false | false | true |
| insurance own-funds account | true | true | false | false | true |
| insurance-AM product funded by verified insurance capital | true | true | false | false | true |
| insurance-AM product funded by third parties or unknown capital | true | false | false | false | true |
| private securities fund | true | false | true | false | true |
| private securities FOF | true | false | false | false | true |
| private equity or venture-capital fund | true | false | false | false | true |
| active broker/fund segregated asset-management plan | true | false | true | false | true |
| other broker/fund asset-management plan | true | false | false | false | true |
| trust plan or QFII/RQFII | true | false | false | false | true |
| sovereign/state investment institution | true | true | false | false | true |
| employee stock-ownership or equity-incentive plan | false | false | false | true | true |
| issuer repurchase or other internal account | false | false | false | true | true |
| custodian, trustee, nominee, registration account, unknown | false | false | false | false | false |

These values follow the beneficial vehicle or capital owner, never the manager,
custodian, trustee, or nominee. Any subtype not present in this table is
`UNCLASSIFIED` and has all flags false until the SOL-owned contract is amended.

### Institution Source Authority

- Public-fund positions remain authoritative from the V2.1 product disclosure
  fact. A matching company shareholder row becomes evidence and cannot add a
  second position.
- Social-pension, bank/insurance, private-fund, employee/internal, and other
  professional positions may be published only as company-side observed
  positions when supported by a top-ten shareholder disclosure or another
  explicitly authorized disclosure scope.
- AMAC or another registry establishes private-fund identity only; it does not
  establish portfolio holdings.
- Employee-plan announcements establish identity, dates, and plan metadata.
  They do not establish a quarter-end holding unless the announcement contains
  a directly comparable position fact.
- F10 remains reconciliation evidence. It cannot overwrite the canonical
  position, amount, ratio, action, or disclosure scope.

### Institution Tables

The sidecar publishes:

- `meta.institution_schema_version`;
- `meta.institution_run_manifest`;
- `meta.base_warehouse_reference`;
- `dim.institution_entity`;
- `dim.investment_vehicle`;
- `dim.holder_alias`;
- `bridge.vehicle_party_role`;
- `fact.holder_disclosure_observation`;
- `fact.observed_institution_position`;
- `fact.institution_scope_event`;
- `audit.institution_classification_evidence`;
- `audit.institution_dedup_conflict`;
- `quality.institution_classification_queue`;
- `mart.stock_institution_period`;
- `mart.institution_stock_period`;
- `mart.institution_industry_period`;
- `mart.institution_class_period`;
- `presentation.institution_quadrant`;
- `presentation.stock_institution_timeline`;
- `presentation.institution_reverse_lookup`;
- `presentation.institution_quality_summary`.

Every V2.2 published row carries `run_id` and
`institution_schema_version = '2.2.0'`. The economic observed-position key is
`(report_period_end, stock_code, vehicle_id)`. Disclosure scope is evidence
about that position and must never create an additional economic position.

### Cross-Source Deduplication

For each canonical position:

1. resolve identity and role before aggregation;
2. prefer the public-fund product fact for a matched public-fund vehicle;
3. collapse identical total-shareholder and floating-shareholder observations
   into one position while preserving both evidence edges;
4. choose the latest valid announcement version within the same source and
   persist all losing versions in the conflict table;
5. never sum a raw holder account and its resolved vehicle;
6. never sum an employee plan with the manager or trustee that operates it.

`observed_shares`, `observed_market_value`, and ownership ratios are summed only
from unique canonical vehicle positions. `manager_count` is the distinct count
of all effective `MANAGER` relationships attached to eligible held vehicles;
`vehicle_count` is the distinct count of eligible canonical vehicles. A
co-managed vehicle may therefore contribute more than one manager but still
contributes its shares and value exactly once at vehicle grain. Manager-level
amount allocation is forbidden unless a source provides an explicit allocation;
otherwise the vehicle amount remains unallocated across its manager list. Both
counts are required and may never be labeled interchangeably as an institution
count.

### Institution Observability And Actions

Each position carries its authoritative `disclosure_scope`, all linked scope
evidence, `scope_comparable`, `observation_status`, `source_authority`, and
explicit null reasons. `observation_status` is one of `OBSERVED`,
`OUT_OF_DISCLOSED_SCOPE`, `NOT_DISCLOSED`, or `UNKNOWN`.

`scope_event` and `position_action` are separate fields and separate facts.
Company top-ten scope events are `ENTERED_TOP10`, `CONTINUED_TOP10`,
`EXITED_TOP10`, and `SCOPE_NOT_COMPARABLE`. Economic position actions are
`NEW`, `ADD`, `REDUCE`, `FLAT`, `EXIT`, and `UNKNOWN`. An entered or exited
top-ten scope event has `position_action = 'UNKNOWN'` and a null capital-flow
amount unless separate complete, comparable position evidence proves an
economic action. A disappearance from a top-ten list is never `EXIT`, never a
zero position, and never assigned a sale amount. True `EXIT` is reserved for
consecutive complete and comparable disclosures that prove a zero position.

For company-holder scope events, `scope_comparable = true` only when both the
previous and current snapshots are successfully fetched, pagination-complete,
request-period matched to provider-returned period, latest-valid versions, free
of unit or denominator quarantine, and from the same endpoint/scope family. A
failed, empty, partial-page, unavailable, mismatched-period, superseded, or
cross-endpoint pair emits only `SCOPE_NOT_COMPARABLE`; it cannot emit
`ENTERED_TOP10` or `EXITED_TOP10`.

Mixed institution charts must filter to one comparable disclosure-scope family
or visibly label the result as a lower-bound observation. Public-fund report
scope and company-shareholder scope cannot be silently combined into one
completeness claim.

Company-holder aggregates are always labeled observed lower bounds. Every raw
observation preserves request period, provider-returned period, announcement
date and announcement version, source row identifier, original units, reported
ratio value, and the ratio denominator definition. Period mismatches, unit
ambiguity, denominator ambiguity, and unresolved latest-version conflicts are
quarantined from canonical positions.

### Institution Identity Keys

- Public funds reuse the exact V2.1 `product_id`, representative share code,
  amounts, and transition facts. The sidecar cannot mint a second public-fund
  identity or recalculate those values from company-holder rows.
- National social-security and basic-pension portfolios use separate registry
  namespaces and preserve the full portfolio/combination number.
- Bank and insurance identities include the legal issuer or owner plus the
  complete product or account identifier; an institution name alone is not a
  vehicle key.
- Private funds use an official product identifier when available. A
  name-derived candidate without a verified registry or exact approved alias
  remains unresolved and cannot be assigned a publishable vehicle identity.
- Employee-plan identities include issuer stock/company, normalized plan name,
  phase or tranche, and effective announcement interval. Similar plan names in
  different issuers or phases never collide.
- Multiple raw accounts may aggregate into one vehicle position only when each
  has a stable account identifier and evidence that the accounts are disjoint.
  Without both conditions, duplicate-account rows are quarantined rather than
  summed.

### Institution API

The sidecar adds the following `/api/v1` routes without changing existing route
semantics:

- `GET /institution-types`;
- `GET /institutions`;
- `GET /institutions/{institution_id}`;
- `GET /stocks/{stock_code}/institutions`;
- `GET /institution-quadrant`;
- `GET /institution-quality`;
- `GET /export?view=institution`.

Institution routes accept explicit period, top-level class, subtype,
disclosure-scope family, count unit (`manager` or `vehicle`), minimum count,
quality, industry, concept, and pagination filters as applicable. Responses and
exports expose both completeness scope and classification confidence.

### Institution Release Gates

- The base Q1 database hash equals the hash recorded before the sidecar build.
- No formal institution row occurs after `2026-03-31`.
- The sidecar has exactly one passed manifest and one base-warehouse reference.
- Canonical observed-position keys are unique.
- Scope events and economic position actions are stored separately and are
  mutually consistent.
- Public-fund sidecar totals reconcile exactly to the V2.1 product facts used as
  their authority.
- No public-fund/company-holder, total/floating-holder, raw-account/vehicle, or
  manager/vehicle duplicate contributes twice.
- Custodian, trustee, nominee, registration, and unknown records contribute
  zero to institution counts and holdings totals.
- Employee/internal rows contribute zero to external-institution and active
  secondary-market rollups.
- Private equity and venture-capital rows contribute zero to active-secondary-
  market rollups unless a manually verified exception is recorded.
- Every unresolved classification remains visible in the quality queue.
- Top-ten disappearance produces no `exit`, zero holding, or fabricated capital
  flow.
- Normal audit and independent SOL hard audit pass against identical sidecar,
  source, SQL, configuration, report, export, and web hashes.

## Schemas And Tables

- `meta.schema_version`
- `meta.run_manifest`
- `audit.snapshot_duplicate_conflict`
- `audit.share_class_position_conflict`
- `audit.quality_check`
- `core.dim_fund_product`
- `core.fact_product_stock_disclosure`
- `core.fact_share_stock_disclosure`
- `mart.fact_top10_transition`
- `mart.fact_full_transition`
- `mart.fact_product_industry_transition`
- `mart.stock_period_metrics`
- `mart.industry_period_metrics`
- `mart.fund_stock_reverse_lookup`
- `presentation.stock_quadrant`
- `presentation.industry_quadrant`
- `presentation.stock_timeline`
- `presentation.quality_summary`

Every v2.1 published row must carry `run_id` and `schema_version = '2.1.0'`.
Readers retain a read-only compatibility path for an explicitly labeled
`2.0.0` warehouse; it returns unavailable v2.1 fields as null and cannot
represent a v2.1 publication.

## Deduplication

1. For `(fund_share_code, stock_code, report_period_end)`, keep the row with the
   latest non-null announcement date, then best source rank, then greatest
   source row number. Persist every losing row in the duplicate audit table.
2. A product key is management-company namespace plus normalized fund name.
   Strip only A/B/C/D/E share-class suffixes (including bare trailing letters
   when the preceding character is not an ASCII uppercase letter). Do not strip
   arbitrary uppercase letters or truncate ETF, LOF, QDII, or other all-caps
   product suffixes. Validate the result against sibling classes within the
   same management-company namespace.
3. For `(product_id, stock_code, report_period_end)`, choose one representative
   share class (A first, then stable code order). Never sum duplicate share-class
   portfolios. Record relative spreads and mark a conflict above 0.5%.

## Transition Semantics

`top10` is ranked by product-level market value, stock code as the tie-breaker.
Actions are mutually exclusive.

Top-10 transitions compare adjacent standard quarter ends. For June and
December disclosures, first rank the complete portfolio and retain its top 10;
then compare that top-10 set with the adjacent March or September top-10 set.
This preserves quarter-over-quarter continuity without treating positions below
rank 10 in a complete disclosure as exits.

- `entered_top10`: current rank <= 10 and prior rank absent or > 10.
- `exited_top10`: prior rank <= 10 and current rank absent or > 10.
- `add`: top 10 in both periods and current shares > prior shares.
- `reduce`: top 10 in both periods and current shares < prior shares.
- `flat`: top 10 in both periods and shares unchanged within tolerance.

For stock or industry top-10 quadrants:

- `x = add_count - reduce_count`
- `net_observed_capital_flow_qfq = sum((current_shares - previous_shares) * announcement_qfq_close)`
  for products present in the top 10 in both adjacent periods.
- `y_product = entered_top10_count - exited_top10_count` remains an auxiliary
  disclosure-range metric and is not the chart Y axis.

V2.1 product metrics retain `x_product` and `quality_grade` for compatibility
and add the following canonical fields:

- `net_breadth_product = add_product_count - reduce_product_count` (the same
  value as `x_product`);
- `gross_action_product = add_product_count + reduce_product_count`; new entry
  and exit counts remain separate migration evidence;
- `breadth_strength = net_breadth_product / gross_action_product` and
  `migration_strength = y_product / (entered_top10_product_count +
  exited_top10_product_count)`; both are null when their denominator is zero;
- `gross_observed_capital_flow_qfq = sum(abs(observed_capital_flow_qfq))` for
  continuous top-10 positions only, and
  `amount_strength = net_observed_capital_flow_qfq /
  gross_observed_capital_flow_qfq`; it is null when the denominator is zero;
- `observable_flow_coverage = observable_flow_product_count /
  continuous_top10_product_count`, null when its denominator is zero;
- for each of `holder_product_count`, `net_breadth_product`,
  `gross_action_product`, `net_observed_capital_flow_qfq`,
  `gross_observed_capital_flow_qfq`,
  `breadth_strength`, `amount_strength`, `migration_strength`, and
  `observable_flow_coverage`, publish `<metric>_qoq_delta` against the
  immediately preceding quarter and `<metric>_yoy_delta` against the exact
  same quarter one year earlier;
- `positive_streak_quarters` is the current consecutive count of quarters
  where net breadth and observed net capital flow are both positive;
  `positive_periods_latest4` is the equivalent count across the current and
  prior three quarters. `recent_4_positive_period_count` remains available as
  the compatibility field.

`full` transitions compare consecutive complete periods only: June and December.
Their actions are `new`, `add`, `reduce`, `exit`, and `flat`.

Industry actions are classified once per `(product_id, industry_l2, period)`
from industry exposure, never by summing stock action counts.
Industry presentation also publishes `constituent_median_report_period_return_pct`
and `disclosed_value_weighted_report_period_return_pct`; the latter uses the
previous period's top-10 disclosed market value and is null when no valid weight
denominator exists.

## Price And Ratios

- Aggregate announcement date is the latest included disclosure date.
- Price date is the latest cached trading date not later than that date.
- Store raw close, QFQ close, adjustment factor, QFQ anchor date, circulating
  market value, source, and an explicit null reason when evidence is unavailable.
- The stock bubble ratio is `top10_disclosed_shares_pct_circulating_shares`,
  calculated as current top-10 disclosed shares divided by the latest
  announcement-date circulating-share denominator. It is not total fund ownership.
- `top10_disclosed_mv_pct_circ_mv` is retained as a separate legacy-compatible
  evidence field and is not used for bubble sizing.
- Top-10 entered/exited rows do not contribute to observed capital flow.
- `report_period_price_trade_date` is the last actual open trading day on or
  before `report_period_end`. Its value is valid when sourced from that trading
  day's direct close, derived from the `pre_close` of the exact next open day,
  or derived as a robust median of disclosure `market_value / shares` at the
  same report period. Older cached trading dates are invalid and must not be
  relabeled as quarter-end prices. When no valid observation exists,
  `report_period_price_null_reason` must be
  `missing_exact_period_end_price`. `report_period_raw_close`,
  `report_period_qfq_close`, `report_period_qfq_anchor_date`, and
  `report_period_price_source` describe that observation. Report-period
  returns use one common QFQ anchor:
  `report_period_return_pct` is quarter-over-quarter,
  `report_period_yoy_return_pct` is exact same-quarter year-over-year, and
  `announcement_interval_return_pct` runs from the prior report's announcement
  price to the current report's announcement price.
- `price_observation_type` and `price_is_derived` describe the report-period
  price fact. They must visibly distinguish a direct period-end trading close,
  the exact-next-open-day `pre_close` observation, and a disclosure-implied
  median observation; the
  2022Q4 `pre_close` baseline is derived and must set
  `price_is_derived = true`.

## API

All routes are under `/api/v1` and the service binds to `127.0.0.1` only.

- `GET /meta`
- `GET /facets`
- `GET /quadrant`
- `GET /stocks/{stock_code}`
- `GET /industries/{industry_name}`
- `GET /funds/{product_id}`
- `GET /quality`
- `GET /export`

`/quadrant` accepts `period`, `entity`, `count_unit`, `industry`, `concept`,
`quality`, `min_fund_count`, and `watch_pool`. API keys are English; visible UI
and exported CSV headers are Chinese.

`/facets` accepts `period`, `industry`, and `concept`. It returns concepts that
coexist with the selected industry and industries that coexist with the
selected concept in the same published report period. `/stocks/{stock_code}`
accepts either a full exchange-qualified code or a unique six-digit code.

`/meta.definitions` defines every v2.1 metric, return, price, quality and
verification field. `/quadrant`, stock timelines, the quality watch pool, and
CSV exports expose these fields when their presentation relation provides
them. A published `2.1.0` warehouse must provide the columns required below;
only an explicitly labeled legacy `2.0.0` warehouse may omit them.

## Minimum Presentation Columns

`presentation.stock_quadrant` must expose at least:

- identity: `report_period_end`, `stock_code`, `stock_name`,
  `industry_l2_name`, `concept_tags`, `quality_grade`;
- product counts: `holder_product_count`, `add_product_count`,
  `reduce_product_count`, `entered_top10_product_count`,
  `exited_top10_product_count`, `x_product`, `y_product`;
- share-code counts with the same names using the `_share_count` / `_share`
  suffixes, including `holder_share_count`, `x_share`, and `y_share`;
- evidence: `latest_announcement_date`, `price_trade_date`, `raw_close`,
  `qfq_close`, `qfq_anchor_date`, `circulating_share_denominator`,
  `circulating_market_value`, `top10_disclosed_shares`,
  `top10_disclosed_market_value`, `top10_disclosed_shares_pct_circulating_shares`,
  `top10_disclosed_mv_pct_circ_mv`, `continuous_top10_product_count`,
  `observable_flow_product_count`, `net_observed_capital_flow_qfq`, and
  `price_source`, `price_null_reason`;
- selection: `recent_4_positive_period_count`, `watch_pool_eligible`, and
  `watch_reason`.

V2.1 requires both stock presentation relations
(`presentation.stock_quadrant` and `presentation.stock_timeline`) to expose:

- all product metrics, deltas, positive-period fields, and coverage fields
  defined in the Transition Semantics section;
- `report_period_return_pct`, `report_period_yoy_return_pct`,
  `announcement_interval_return_pct`, `report_period_price_trade_date`,
  `report_period_raw_close`, `report_period_qfq_close`,
  `report_period_qfq_anchor_date`, `report_period_price_source`, and
  `report_period_price_null_reason`;
- `price_observation_type`, `price_is_derived`, `holding_quality_grade`,
  `valuation_quality_grade`, `analysis_ready_grade`, and
  `verification_status`.

`presentation.industry_quadrant` must expose the same product metrics,
deltas, positive-period fields, coverage, and four quality/verification
fields. Report-period prices and returns remain stock-grain evidence and are
not required on the industry relation.

A positive period for `recent_4_positive_period_count` requires both
`x_product > 0` and `net_observed_capital_flow_qfq > 0`. `watch_pool_eligible`
is true only when quality is A/B, current breadth and observable capital flow
are both positive, current holder product count is at least 5, and at least
three of the latest four periods are positive.

`presentation.industry_quadrant` uses the equivalent count and selection
columns at `industry_l2_name` grain. `presentation.stock_timeline` retains the
stock identity, period, both count units, axis values, holder counts, price
evidence, ratio, and quality columns for every published quarter.

Industry quality is conservative: it is the weakest stock quality grade among
the industry's constituent stock-period rows, never the best available grade.

`mart.fund_stock_reverse_lookup` must include period, product id/name,
representative share code/name, stock code/name, second-level industry,
top-10 action, previous/current shares and market value, quality grade, and
watch reason. API serializers may add friendly aliases, but SQL and reports use
these canonical columns.

## Release Gates

- The formal Q1 warehouse contains no published period after 2026Q1.
- A Q2 warehouse may contain only `2026-06-30`, must be labeled provisional,
  and must carry `release_status`, `coverage_as_of`, `is_provisional`, and
  source/quality evidence for every published scope.
- Q2 `FETCHED_PARTIAL` and `QUARTERLY_COMPLETE` cannot publish full-holdings
  migration; only `INTERIM_COMPLETE` can.
- No duplicate product-stock-period keys.
- Exactly one transition action per transition key.
- Product-level amounts never sum repeated share classes.
- Legacy event/trend tables do not occur in presentation view definitions.
- `meta.run_manifest.status = 'PASSED'` before atomic publication.
- A `2.1.0` manifest may be marked `PASSED` only after all required v2.1
  presentation columns are present. In particular, a derived 2022Q4 price
  baseline must be disclosed by `price_observation_type` and
  `price_is_derived`; F10 status remains external verification only.
- Normal audit and hard audit must both pass against identical file hashes.
- Q1 database, data artifacts, runtime state, and file hash remain unchanged
  before and after every Q2 run.
