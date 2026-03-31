# Glossary

## `Bucket`

A single Polymarket `YES/NO` market representing a temperature outcome or temperature range within a city/day event.

## `Distribution`

The internal probability distribution over possible maximum temperatures for a city on a target date.

## `Fair Value`

The model-derived price implied by the internal temperature distribution for a specific bucket.

## `Edge`

The difference between the model-implied value and the market-implied value.

## `EV`

Expected value before execution penalties.

## `EV_net`

Expected value after fees, fill penalties, and execution constraints.

## `Maker-Only`

Orders must rest on the book and must not cross the spread.

## `t0`

The city-local time when the strategy begins managing that day's market.

## `t1`

The fixed interval at which open orders and existing positions are reevaluated.

## `Positive-EV Candidate`

A trade candidate whose `EV_net` exceeds the configured entry threshold.

## `Early Exit`

Passive reduction or closure of an existing `YES` position before market resolution.

