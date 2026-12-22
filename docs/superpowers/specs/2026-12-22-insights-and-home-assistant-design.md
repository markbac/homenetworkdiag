# Insights and Home Assistant messages: design

Approved 2026-12-22. Two pull requests, in this order.

## Why

The analysis lists every symptom separately (79 issues on a six-unit mesh, 27 of them "new open port") and one weak
backhaul appears as five issues. It also missed a real event: two speakers fell to about a tenth of their normal link
speed for 23 minutes and stopped playing, and the only trace was a long-standing low "slow Wi-Fi link". Sending that
list to a phone would be noise, so the analysis is improved first.

## Goals

- One finding per problem, with a likely cause, its evidence and one thing to do.
- Notice a device falling far below its own normal speed, and interference that slows several at once.
- The 3-5 findings that matter first on the Overview; everything else still reachable.
- A daily summary on the phone, and a phone alert only for what needs action now.

Not goals: an AI service (network data stays at home, and each finding must trace to its evidence); naming the appliance
behind interference; changing router settings; removing any existing issue rule.

## Approaches

1. **Rules that group existing issues (chosen).** Explainable, testable, no data leaves the house. Only finds what a rule covers.
2. Rank the existing list. Cheap, but still shows five entries for one fault and misses speed drops.
3. Have a language model write the summary. Reads well, but sends network data out, costs money and can't be traced.

## PR 1: insights

- **Normal speed.** Learned per device and band from the last 7 whole days. A slow spell is at least 5 minutes at or below a
  quarter of the usual speed, allowing one better reading in between.
- **Interference.** Two or more devices on one unit's 2.4 GHz radio start a slow spell within 2 minutes of each other, with
  signal no more than 6 dB below their usual. Devices that spend over 5% of readings in slow spells are left out.
- **One device alone.** Raised as low, only for devices that stay put or are watched, and only if it had at most one such
  spell in the 7 days before.

  *Changed after trying it on 8 days of recorded data.* The first idea (skip any device that is ever that slow) judged 8 to 32
  of 72 devices and missed the event this was designed for. Slowing together is the reliable sign: the rule above gave three
  results in 8 days, two of them that event seen on two units. Link speed also falls when a device is idle, so a lone slow
  spell is weak evidence.
- **Grouping.** A new pure module turns issues into insights: unit link trouble, interference, crowded or failing radio,
  and so on. Issues no rule claims stay single. Each insight lists the issues behind it.
- **Ranking.** Severity, then whether it is happening now, then devices affected. Info issues never become insights.
- **Overview** shows the top five, with the full issue list below as today.

## PR 2: Home Assistant

- Uses the existing Home Assistant address and token. Everything is off until the user turns it on.
- **Daily summary** at 08:07 local, once a day: health score and the top three insights, to a chosen notify service.
- **Phone alerts**: a mesh unit down for 5 minutes; a watched device offline, or far below its normal speed, for 5 minutes.
  None from 22:00 to 07:30, and one message per problem until it clears.
- **Events** on the Home Assistant bus for the rest: channel change, mass drop, high-severity issue opened or cleared.
- A failed send is logged and never blocks polling.

## Left to the builder

Exact thresholds within the rules above (check them against recorded data), wording, and module layout.
