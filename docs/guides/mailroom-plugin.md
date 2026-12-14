# Running chat-cards as a mailroom plugin

[mailroom](https://github.com/CalamooseLabs/mailroom) is the streaming daemon of a
stream box. Its dashboard has a list of small servers it can run beside itself,
which it calls plugins: an operator installs one, gives it its settings and
secrets, starts, stops, updates and removes it, without a `nixos-rebuild`.
chat-cards is one of them.

The plugin runs the same server as `services.chat-cards` of the
[NixOS module](../reference/nixos-module.md), with the same pages and the same
[API](../reference/http-api.md). What differs is who starts it and where its
settings, secrets and data live. This page is for the operator of such a box:
what the install asks for, what each field becomes on chat-cards' command line,
and what the plugin does not do that the module does.

## Where the plugin comes from

Not from this repository. The list of plugins is the flake output
`mailroomPlugins` of [antlers](https://github.com/CalamooseLabs/antlers)
(`flakes/mailroom-plugins/catalogue.nix` there), which mailroom reads by default.
Its entry `chat-cards` describes the plugin: the port, the settings, the secrets,
the overlay and the scanner page. The package behind the entry,
`mailroom-plugin-chat-cards`, is antlers' too. It is a short entry point
(`flakes/mailroom-plugins/plugins/chat-cards.nix`) that turns what mailroom hands
over into the command line of this repository's `bin/chat-cards` and starts it.

antlers takes this repository as a flake input. The server a plugin runs is
therefore the one of the revision antlers is locked to, not the newest commit
here. The plugin's version says which: `0.1.0+0fc8e39.ec1f48` is version 0.1.0
of this package at revision `0fc8e39` of this repository (the last part changes
with antlers). A change made here reaches a stream box in three steps: it is
merged here, antlers moves its lock (`nix flake update chat-cards`, in antlers),
and the operator presses *Refresh list* and then *Update to …* on the
dashboard.

Two documents cover what this page leaves out. mailroom's `docs/PLUGINS.md` has
the dashboard: the *Plugins* view, the states of a card, ports, logs and
backups. antlers'
[mailroom plugins README](https://github.com/CalamooseLabs/antlers/blob/master/flakes/mailroom-plugins/README.md)
has the contract between mailroom and a plugin.

## Install it

On the dashboard: *Plugins*, then *Fetch list* (later *Refresh list*), then
*Install* on *Chat Cards*. mailroom builds the package on the box at that
moment, so install off air and with the Internet reachable. antlers builds the
plugin from this repository's full package, video tools included: the plugin
with everything it needs is about 460 MiB, a little more than half of it ffmpeg
and what only ffmpeg needs. (`packages.<system>.chat-cards-server` of this
flake is the server alone. A plugin built from it measures about 220 MiB, and
the plugin uses it once antlers has been changed to.)

The dialog shows:

| Part | For this plugin |
|---|---|
| *What it adds* | the OBS overlay *Pack reveal* in the scenes live and low, hidden at first; a page of its own, *Scanner*; port 8787, which it wants open to the LAN because the producer's phone opens `/scan` |
| *Optional secrets* | the three [secrets](#secrets) |
| *Advanced* | the *Port* (8787) and *Let other devices on the network open it*, which is ticked for this plugin |
| *Start it after the install* | ticked |

None of the [settings](#settings) is in the dialog. mailroom asks there for
required settings only, and chat-cards has none. They are on the plugin's card
under *Settings* once it is installed.

Before you press *Install*:

- **The plugin does not start without the CardSight key unless mock mode is
  on**, and mock mode is off by default. Type the key into the dialog. To
  rehearse without a key, untick *Start it after the install*, turn *Mock mode*
  on under *Settings*, then press *Start*.
- **A phone reaches the scanner only when the host's firewall opens the port
  too.** See [Who can reach it](#who-can-reach-it).

## Settings

Each setting becomes at most one argument of `chat-cards`. A value travels as
`--flag=value`, so that it can never be read as another flag. A save does not
restart the plugin: its card shows *restart to apply* until you press
*Restart*.

| Setting | Key | Default | On the command line |
|---|---|---|---|
| *Mock mode* | `mock` | off | `--mock` when on. When off, the key is required (below) |
| *Card segment* | `segment` | `pokemon` | `--segment=<value>`. Empty or `auto`: the API detects the segment |
| *Cards per pack* | `packSize` | `5` | `--pack-size=<n>`. A whole number from 1 to 50 |
| *Report URL* | `reportUrl` | `http://127.0.0.1:8081/api/turn-report` | `--report-url=<url>`. Empty: the flag is left out and nothing is reported |

Folded under *Advanced*:

| Setting | Key | Default | On the command line |
|---|---|---|---|
| *API requests per second* | `rateLimit` | `3` | `--rate-limit=<n>`. From 0 to 100; 0 turns the limit off |
| *Pricing: lookback* | `pricingPeriod` | `1y` | `--pricing-period=<value>`. Empty: the flag is left out and chat-cards uses its own default, which is `1y` as well |
| *Pricing: listings* | `pricingListingType` | `auction` | `--pricing-listing-type=<auction, fixed or both>` |
| *Pricing: sale records per card* | `pricingLimit` | `50` | `--pricing-limit=<n>`. A whole number from 1 to 1000 |
| *Pricing: statistic* | `pricingStatistic` | `median` | `--pricing-statistic=<median, mean or latest>` |
| *Pricing: estimate without sales* | `pricingFallbacks` | on | `--no-pricing-fallbacks` when off |
| *Bulk value* | `bulkValue` | `0.1` | `--bulk-value=<n>`. From 0 to 1000 |
| *Keep unidentified scans* | `keepUnmatched` | off | `--keep-unmatched` when on |

What the pricing settings mean is in
[how prices are calculated](../reference/pricing.md).

Three more arguments come from mailroom and not from a setting:

| Argument | Value |
|---|---|
| `--host` | `127.0.0.1`, or `0.0.0.0` when other devices may open the plugin |
| `--port` | the plugin's port, 8787 unless you changed it |
| `--state-dir` | the plugin's data directory |

mailroom checks a number against its range when you save it. A pack size or a
record count with a fraction passes that check and is refused when the plugin
starts: the card reads *Failed* with one line that names the setting.

The plugin never passes `--token-file`, `--api-key`, `--api-base`, `--tls-cert`
or `--tls-key`, and has no counterpart to the module's `extraArgs`.

## Secrets

A secret is typed on the dashboard, in the install dialog or later under
*Secrets* on the card. mailroom keeps it in a file, and chat-cards is told the
file's path, never the value:

| Secret | Key | On the command line | What it is for |
|---|---|---|---|
| *CardSight AI API key* | `api-key` | `--api-key-file=<file>` | identifies the scanned cards; every scan is a billed call. Required unless mock mode is on |
| *PriceCharting API token* | `pricecharting-token` | `--pricecharting-token-file=<file>` | makes PriceCharting the first price source and CardSight the fallback |
| *multichat report token* | `report-token` | `--report-token-file=<file>` | the bearer token for multichat's `/api/turn-report`. Leave it empty unless multichat has one set; see [the giveaway loop](#the-giveaway-loop-with-multichat) |

A secret that is not set has its flag left out. One that holds only white space
counts as not set. chat-cards reads each file once, at start: after saving a new
value, restart the plugin.

**Without the key and without mock mode the plugin refuses to start.** The card
reads *Failed* with the line

```
mailroom-plugin chat-cards: there is no CardSight API key: save the secret "CardSight AI API key", or turn the setting "Mock mode" on to rehearse without one
```

and mailroom does not start it again until you save a secret or a setting, or
press *Restart*. The server by itself is more lenient: started without a key it
comes up, warns once in its log and then fails every scan. On a stream that
looks like a working plugin until the first card, so the plugin's entry point
stops it at the start.

### Nothing else configures the plugin

chat-cards reads a number of environment variables as defaults for its flags,
and prefers a systemd credential (`$CREDENTIALS_DIRECTORY/api-key`, `token`,
`pricecharting-token`, `report-token`) over the flag that names a file. The
plugin's entry point removes all of them before it starts the server:
`CREDENTIALS_DIRECTORY`, `CARDSIGHTAI_API_KEY`, `CHAT_CARDS_HOST`,
`CHAT_CARDS_PORT`, `CHAT_CARDS_STATE_DIR`, `CHAT_CARDS_API_BASE`,
`CHAT_CARDS_SEGMENT`, `CHAT_CARDS_API_KEY_FILE`, `CHAT_CARDS_TOKEN_FILE`,
`CHAT_CARDS_PRICECHARTING_TOKEN_FILE`, `CHAT_CARDS_REPORT_URL`,
`CHAT_CARDS_REPORT_TOKEN_FILE` and `CHAT_CARDS_REPORT_TOKEN`. The settings and
secrets on the dashboard are the only source.

## What is different from the NixOS module

| | NixOS module (`services.chat-cards`) | mailroom plugin |
|---|---|---|
| Configured in | the NixOS configuration; a change is a rebuild | the dashboard; a change is a *Restart* |
| Secrets | files named by `apiKeyFile` and the other `*File` options, through `LoadCredential=` | typed on the dashboard, stored by mailroom |
| Data | `/var/lib/chat-cards` | mailroom's directory for the plugin, `/var/lib/private/mailroom-plugins/chat-cards` |
| Access token | `tokenFile` | not offered |
| No key, no mock mode | the configuration does not evaluate | the plugin refuses to start, with one line on its card |
| Reporting to multichat | off unless `report.url` is set | on: *Report URL* has multichat's address on the same box as its default |
| HTTPS | `tls.certFile` and `tls.keyFile` | not offered: plain HTTP |
| Unit | `chat-cards.service`, with this repository's restart settings and hardening | `mailroom-plugin@chat-cards.service`, with mailroom's |
| Log | `journalctl -u chat-cards` | *Log* on the card, or `journalctl --namespace mailroom-plugins -u mailroom-plugin@chat-cards.service` |

### The data directory is mailroom's

The session, the producer's photos and the cached card art are the files the
[module reference](../reference/nixos-module.md#state) lists, written the same
way. They live in the directory mailroom keeps for the plugin, which on the box
only root and the plugin's own user can read. *Remove* on the card keeps the
directory unless you tick *Also delete its data*, and a later install picks the
kept data up again.

### There is no access token

The module's `tokenFile` puts every page and the API behind a shared token.
With it, every request but `/healthz` is answered with 401 until the caller
presents the token. A plugin cannot work that way. mailroom builds the address
it gives OBS from the plugin's entry in the list, and that address carries no
token: the full-frame overlay source would show chat-cards' "Token required"
page on program while the plugin's card reads *Running*. multichat's draws
would open no pack either. So the plugin has no such secret, names no token
file, and removes `CHAT_CARDS_TOKEN_FILE` and `CREDENTIALS_DIRECTORY` from the
server's environment so that none can be switched on from outside.

### Who can reach it

mailroom puts no login in front of a plugin's port, and without the access
token chat-cards has none of its own. Whoever can open port 8787 can use the
scanner: scan (each scan is a billed CardSight call), open and close packs,
change names and prices, delete cards and reset the session.

Three things decide who that is:

1. With *Let other devices on the network open it* off, the plugin listens on
   `127.0.0.1`. OBS and multichat on the same box reach it; a phone does not.
2. With it on, the plugin listens on `0.0.0.0`, every IPv4 address of the box,
   from its next restart.
3. The host's firewall still has to open the port, in the NixOS configuration:
   `services.mailroom.plugins.openPorts = [ 8787 ];` for every address, or
   `services.mailroom.plugins.openPortsFrom."8787" = [ "192.168.1.0/24" ];`
   for the listed addresses only.

**Open the port only to a network you trust, and never forward it to the
Internet.** Where the producer's phone has a fixed address, `openPortsFrom`
with that address is the narrowest setting that still works.

## The overlay and the scanner page

**The overlay.** The plugin adds one browser source to OBS, *Overlay cards*
(labelled *Pack reveal*): the page `/overlay`, 1920 by 1080, on the scenes live
and low, hidden until you show it. OBS loads it from `http://127.0.0.1:8787`,
so the overlay works with the port closed to the network. It is the page
[setup](setup.md#4-add-the-overlay-to-obs) describes, and it redraws from a full
snapshot whenever it reconnects, so a restart of the plugin costs it nothing.
The plugin has no setting for that page's query parameters (`?scale=`,
`?history=`, `?chase=`): the source's address is the plain path.

A host whose own configuration already defines an overlay named `cards` keeps
that one, and the plugin's reads *shadowed by the host configuration*.

**The scanner.** `/scan` is the plugin's page *Scanner*. Its card links to it
once other devices may open the plugin, and the producer opens
`http://<the box's address>:8787/scan` on the phone. The plugin serves plain
HTTP, so the scanner uses the system camera, one extra tap per card. The live
preview needs HTTPS in front of the port, which is the host's to provide; see
[setup](setup.md#3-point-the-phone-at-it). The loop on air is the
[runbook](runbook.md)'s, unchanged.

## The giveaway loop with multichat

[The giveaway loop](giveaway-loop.md) has two halves, and with both programs
installed as plugins on one box each half is one field:

| Direction | Where | Field |
|---|---|---|
| multichat opens a pack here for each drawn winner | the multichat plugin | *More settings (JSON)*: a subscriber with the `chat-cards` adapter |
| chat-cards reports each pack to multichat's ledger | this plugin | *Report URL* |

*Report URL* needs no change when both plugins are on their default ports: its
default, `http://127.0.0.1:8081/api/turn-report`, is the multichat plugin. The
multichat side is the JSON the giveaway guide shows, with this plugin's
address:

```json
{
  "giveaway": { "enabled": true, "channel": "yourchannel" },
  "integrations": {
    "subscribers": [
      {
        "name": "chat-cards",
        "adapter": "chat-cards",
        "baseUrl": "http://127.0.0.1:8787",
        "events": ["giveaway.turn.start"],
        "packSize": 5
      }
    ]
  }
}
```

Both calls stay on loopback. They work with *Let other devices on the network
open it* off for either plugin, and **neither needs a token**: leave this
plugin's *multichat report token* empty, and in the multichat plugin leave
*Pack report token* and *chat-cards access token* empty. The last of those is
for a chat-cards that asks for an access token, which this plugin never does.

If multichat's *Pack report token* is set, multichat asks every caller for it,
this box included. Save the same value here as *multichat report token*, or
every report is answered with HTTP 403.

Neither plugin has to start before the other. chat-cards resends the whole
session when it starts and when multichat comes back, as
[Catching up](giveaway-loop.md#catching-up) describes. Mock mode reports like a
real run, so the whole loop can be rehearsed with *Mock mode* on.

Without a multichat on the box the default *Report URL* points at nothing.
That never holds up a reveal: a report that fails is a line in the log, and
chat-cards retries in the background. Empty the field to turn reporting off.

## Is it working

*Running* on the card means that `/healthz` answers. It answers as soon as the
server listens, before either key has been verified, and whatever the verdict
is. To see the keys' state, ask the server on the box:

```bash
curl -s http://127.0.0.1:8787/healthz
# {"ok": true, "mock": false, "cardsight_key": true, "cardsight_auth": true,
#  "pricecharting": null, "checks": "done"}
```

`cardsight_auth` is `true` for a verified key, `false` for one CardSight
refused, and `null` while there is no verdict; `checks` says whether a `null`
is final. [Setup](setup.md#2-run-it) has the details. A refused key is not asked
about again: save the right one and restart the plugin.

*Log* on the card shows the server's output: its own messages and one line for
every HTTP request, except a health check that succeeded. mailroom asks
`/healthz` every 15 s, and a line for each of those would push the lines of the
start out of the dashboard's view of the newest 200 lines within an hour. A
health check that fails is written. `/healthz` keeps the verdict on the keys,
and the journal on the box keeps every line the server writes, which leaves
out the same health checks:

```bash
journalctl --namespace mailroom-plugins -u mailroom-plugin@chat-cards.service
```

## Moving from the NixOS service to the plugin

The service and the plugin are two servers that want the same port and keep
their data in two different directories. Installing the plugin beside a running
`services.chat-cards` moves nothing: the plugin cannot start while the service
holds the port, and when it does start it has an empty session.

The move is a step of the host's NixOS configuration, not of this repository
and not of the plugin:

1. The service is turned off in the configuration.
2. Its data directory is copied to the plugin's, before the plugin first
   starts: from `/var/lib/private/chat-cards` (where systemd keeps the
   `/var/lib/chat-cards` of a unit with `DynamicUser`) to
   `/var/lib/private/mailroom-plugins/chat-cards`. The files are the same in
   both places, so the session, the photos and the cached art carry over as
   they are.
3. The secrets are typed into the plugin's dialog. Nothing copies them from
   where the module's `*File` options pointed.

On The Company's stream box this is done by its configuration, cala-m-os: one
switch there takes the service out and copies the directory before the plugin
starts, and leaves the original untouched as the way back. The steps, the
checks and what the move costs are documented in that repository.
