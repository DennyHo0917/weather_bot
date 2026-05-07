# Strategy Spec

## Objective

Price each temperature bucket from the internal forecast distribution and trade only when the modeled edge remains positive after execution assumptions and configured penalties.

## Universe

- Discovery is global-scan driven.
- `POLYMARKET_TEMPERATURE_TARGET_CITIES` is an optional filter, not the sole universe driver.
- `POLYMARKET_TEMPERATURE_BLACKLIST_CITIES` blocks new entries for named cities, including breakout-driven entries, without removing them from maintenance.
- Active participation is limited to same-local-day events.

## Trade Direction

- Candidate generation can produce both `buy_yes` and `buy_no`.
- Current scheduler behavior:
  - `buy_no` entries can be executed.
  - `buy_yes` entries are analyzed and logged but not submitted.
- Exit logic manages filled positions through sell intents and cancel/replace maintenance.

## Candidate Families

- Ordinary same-day `buy_no`
  - driven by forecast band exclusion against the event bucket set, using a
    one-bucket protected band on each side of the effective same-day high
    anchor. The anchor starts from the Wunderground official predicted high and
    is adjusted by current official observations plus METAR trend context.
  - requires a successful same-day official observation with latest and observed
    high values, but tail cooling or pullback confirmation is not a hard
    pre-generation gate.
  - clear or partly clear warming conditions before the predicted peak keep the
    raw Wunderground anchor protected and add a higher tail-risk anchor. Rain,
    thunder, fog, or suppressive cloud after the local nowcast guard, plus
    confirmed post-peak cooling, can add the observed-high bucket to the same
    unified protected anchor set without replacing the raw Wunderground bucket.
  - AviationWeather METAR supplements provide tail-risk context for audit and
    stop-loss decisions when they show strong blockers such as rain, fog,
    thunder, low visibility, suppressive cloud, or near-saturated air.
  - when the latest observation is still near the predicted high, the first
    unprotected bucket above the forecast band is skipped.
  - when the real observed high has not been confirmed as cleared, the first
    unprotected bucket above the effective protected band is also skipped. This
    dynamic upper-tail guard does not persist into the protected anchor state.
  - high-anchor protection is maintained as one unified protected-anchor set.
    It combines the raw Wunderground anchor, guarded observed-high anchors,
    primary provider highs, and METAR trend context directly. This unified set
    gates ordinary same-day `buy_no` candidate generation and protected-band YES
    basket paper records, and is persisted in the same-day anchor state. The
    high-anchor correction records remain as audit records for the applied
    correction and the extra protected bucket labels.
  - provider highs can add upper-tail protection through either provider median
    support or, when at least three primary provider highs are present, a highest
    provider bucket that is one typical bucket above Wunderground. If there is
    neither a cooling trend nor suppressive METAR context and Wunderground is at
    least two typical buckets above the observed high, the next higher
    Wunderground bucket is also protected. Suppressive METAR context prevents
    latest-near-high alone from adding that extra upper bucket.
  - when a same-day official observation is available after the local nowcast
    guard time, near-observed buckets are excluded if the official forecast high
    is still far above the observed high.
- Breakout `buy_no`
  - triggered from official observation invalidation of lower buckets.
- Pre-breakout `buy_no` paper observations
  - watch the current finite bucket that contains the official observed high when
    observation trend evidence is warming, from event-local midnight until the
    official forecast predicted peak local time.
  - estimate breakout against that current bucket's next integer threshold
    (`upper + 1`), so a 27C exact bucket checks 28C-or-higher and a 60-61F
    range bucket checks 62F-or-higher. Open-ended wide buckets are skipped.
  - next-bucket proximity uses the legacy continuous trigger gap limit of 0.75C
    equivalent. Wunderground-style rounding uses `.7` as the next-bucket cutoff
    for both Celsius and Fahrenheit market units, while source-observation tick
    distance is retained as audit context.
  - breakout probability is a local nowcast from official observations and METAR
    context, but entry qualification requires `breakout_ready` warming. Records
    with only "latest still at observed high" or "clouds do not suppress
    heating" evidence remain diagnostic and do not open paper or live positions.
    Candidate warming is capped below ready warming and is not entry-qualified.
  - near the official forecast peak time, the official forecast high acts as a
    veto: if it still does not reach the next bucket's trigger and the latest
    observation is not close enough, live pre-breakout is skipped.
  - once a taker paper record for the same event and NO token settles as a
    finalized non-breakout loss, live pre-breakout re-entry for that token is
    blocked.
  - use an event-local midnight-to-predicted-peak window, separate from the
    ordinary `buy_no` forecast-peak window.
  - record separate taker and maker qualification fields so the two alpha ideas
    can be evaluated independently; default paper entry caps are 0.80 for taker
    and 0.70 for maker.
  - qualified taker entries require visible NO ask depth across the best three
    ask levels for the simulated size, with simulated taker VWAP at or below the
    entry cap, and are tracked in an append-only paper journal from `opened`
    through `settled` records with simulated PnL. Maker quotes remain diagnostics
    unless a real fill source is added. A breakout above the target bucket
    settles NO as won immediately; non-breakout positions wait for finalized
    observations.
  - when `POLYMARKET_TEMPERATURE_PRE_BREAKOUT_ORDER_SHARES` is configured, the
    qualified taker side can enter live as `entry_source=pre_breakout`; live
    submission uses FAK and rechecks the best three NO ask levels for the
    configured size. If the three-level simulated taker VWAP is at or below the
    entry cap, the FAK limit price is set to the last ask level required to fill
    the configured size.
- Pullback `buy_no`
  - triggered from the first official pullback that invalidates higher buckets.
- `buy_yes`
  - still priced and ranked, but not currently executed by the batch scheduler.
  - protected-band YES baskets are simulated through a dedicated paper journal
    from the ordinary same-day `buy_no` corrected protected-anchor set. A basket
    qualifies only when the live YES ask sum across still-possible protected
    buckets is at most 0.96, the net entry EV is positive after fees, and each
    leg has at least 20 shares available across the best three YES ask levels.
    Basket cost and EV use the simulated 20-share taker VWAP for each leg.
    Buckets already invalidated by the observed high are excluded.
  - qualified YES baskets open at most once per event / protected anchor /
    remaining-leg set. The simulated basket size is fixed at 20 shares, and the
    paper lifecycle waits for a finalized official observation before recording
    payout and realized PnL. These records still do not create trade candidates,
    execution intents, or live submissions.

## Forecast And Pricing

- `buy_yes` analysis uses the configured multi-provider forecast ensemble.
- protected-band YES basket paper logging consumes the ordinary same-day
  `buy_no` corrected protected-anchor set and live YES asks, so it remains
  available in buy-no-only runtimes.
- `buy_no` execution paths use Wunderground official forecast / observation data;
  they do not depend on the configured primary provider ensemble when `buy_yes`
  is disabled.
- same-day high-anchor correction logs may read the configured primary provider
  ensemble to extend the unified protected-anchor set. In buy-no-only runs,
  primary providers can be fetched as an anchor-protection sidecar while pricing
  still remains on the Wunderground official-only path.
- All temperatures are normalized to Celsius internally.
- Fair values and EV are computed before ranking.
- Risk approval uses the already-computed candidate EV; execution does not recompute fair value.

## Current Sizing Model

- Ordinary `buy_no` size is driven by `POLYMARKET_TEMPERATURE_ORDER_SHARES`.
- Breakout `buy_no` size is driven by `...BREAKOUT_ORDER_SHARES`.
- Pullback `buy_no` size is driven by `...PULLBACK_ORDER_SHARES`.
- Compatibility notional-cap fields still exist in config, but the active entry policy is share-count based.

## Exit Behavior

- Passive exits are preferred.
- Required exits may use more aggressive pricing than passive exits.
- Same-day exact observed-bucket hits can force ordinary `buy_no` inventory into
  exit-required maintenance only after a matching observed touch inside the
  official predicted peak local time window, currently +/- 90 minutes, has aged
  past the confirmation gate. Observed touches outside that window do not imply
  that the daily high has already been reached. When the forecast still calls
  for a higher bucket, the hit is treated as possible warming-through until
  observed warming stalls long enough.
