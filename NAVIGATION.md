# Provider-neutral navigation SDK

Sailplay 0.1.1-61 adds the experimental `org.sailplay.Navigation1` contract,
desktop declaration discovery, a car guidance template and Python navigation
provider/client helpers. Applications publish named maneuvers, distances in
meters, remaining duration and explicit driving side on their existing D-Bus
identity. The template owns a car presentation session and shares the backend
with a phone client.

The instrument sender now consumes the neutral model. Organic Maps v1 snapshots
pass through a legacy adapter that retains their turn and distance conversions.
SDK snapshots come from the validated car UI publisher. An expired publisher,
expired guidance or ambiguous providers clears previously active instructions.
Provider-specific state and unit conversions belong to the adapter.

The existing vehicle subscription and acknowledged iAP2 queue remain the sender
entry point. Real vehicle acceptance of a new SDK navigation provider still
requires a subscribed projection session. [SDK contract and examples](sdk/README.md)

# Enabled sender: Sailplay 0.1.1-37

Authenticated RFCOMM workers now send 0x5202 followed by 0x5201 when the
receiver subscribes with 0x5200 and advertises both messages in identification.
The existing acknowledged/retried iAP2 queue serializes navigation with control
traffic and keeps at most one guidance update in flight. 0x5203 cancels the
subscription. A fresh 0x5200 resends the current snapshot.

Receivers that advertise 0x5204 get an explicit maneuver count and an independent
lane event before the route update that selects it. The route hides lanes when
the provider has no usable lane data. On route end, or when a new subscription
has no active route, they receive state 0 with an empty maneuver list, zero
count and hidden lanes. Receivers with the original 0x5201/0x5202 pair use state
2 to end guidance because HSAE suppresses state 0 before the instrument bridge.
The extended fields follow the [mib2q-carplay-rgi protocol notes](https://github.com/luka-dev/mib2q-carplay-rgi/blob/main/docs/cluster-and-rgi/IAP2_ROUTE_GUIDANCE_TLVS.md).

The route includes component ID, maneuver index/list, raw distances in meters,
metric display strings, remaining seconds and road names. Apple turn values
are mapped from Organic Maps using DiPlay's BydManeuverCodes and iPhone fixture
parser. Right-hand traffic is the current default; automatic country-specific
driving side is not implemented. Unknown maneuvers use type 0, not an invented
arrow. The driving-side parameter is **8**: the event bridge's decimal offset
404 from maneuver base 0x380 is 0x514, correcting the earlier parameter-7 note.

Persistent logs record subscription, source state, sequence, turn and frame IDs;
road names and destinations are never recorded. The installed map exporter is
opt-in for apps launched by Sailplay. Real vehicle instrument output still
requires a subscribed session with an active Organic Maps driving route.
No head-unit system files or MCU configuration are changed.

## Deployment verification (2026-10-22)

Installed `harbour-sailplay-0.1.1-37.aarch64` on JollaPhone2026 at
192.168.3.240. `sailplay.service` is active/running; installed sender SHA256:
`e3640961fb8d0d815fb2f31288d158a93e55101fe068e0d80efc7ae057795a8e`.
Organic Maps `2026.10.22-1` remains installed. Runtime imports and feed reader
pass; feed is absent because no projected navigation is active. Bluetooth is
powered off and all head units are disconnected at verification time, so no
live subscription, navigation packet ACK or instrument display is claimed.

21 navigation codec/feed/sender tests plus 4 RFCOMM transport tests passed on
Linux. RPM was extracted and sender, compositor and translation payloads
matched the source/build outputs. Package SHA256:
`ec22c49631099f8547169b32aa7ab8577b904210d53f7a7fa1c7de26e4af99a7`.

The sections below preserve the earlier implementation stages as history.

# Instrument navigation integration

## Stage 1: receiver field codecs and subscription diagnostics

Implemented, but not enabled as a navigation sender:

- `carplay_proto/navigation.py` encodes the route and maneuver fields traced
  through the HSAE receiver's event bridge.
- Each RFCOMM worker tracks authenticated `0x5200` start and `0x5203` stop
  requests. Existing persistent Bluetooth logs record the component ID and
  requested option IDs. Road names, destinations and packet bodies are not logged.
- Invalid navigation requests are logged without terminating an otherwise
  working projection session. State is reset with the RFCOMM worker.
- This stage sends no navigation frames and does not change the head unit,
  MCU/CAN configuration, or the installed map application.

The frame builders describe the receiver-consumed subset. They do not yet
claim full iAP2 route-guidance conformance: component/index fields, maneuver
lists, enum meanings and subscription option semantics need further validation.
Do not connect arbitrary Organic Maps enum values to these builders.

## Receiver evidence

Read-only inspection on 2026-10-22 used the image mounted in **Ubuntu-22.04**
at `/mnt/system`, not Ubuntu-24.04. The receiver library is:

```
/app/carplay/libs/libiAP2.so
SHA256 f7f28e152d1791a38c91ee4495297c5ea078bd6f30386dcde121413f21d9a29f
```

Analysis used `aarch64-linux-gnu-objdump`; no REA Evidence record was produced.
The connected REA tools were unavailable and the diagnostic CLI failed on a
missing npm-cache package.json. The saved disassembly and input digest remain
under the ignored `diagnostics/navigation/` directory. No receiver code ran.

The mounted `/app/carplay/ipodconfig.xml` declares
`RouteGuidanceDisplayComponent` ID 9, with 30-character text limits. This is
configuration evidence, not proof that the live receiver has subscribed.

| Message | Receiver function / ELF VA | Confirmed behavior |
| --- | --- | --- |
| `0x5200` | `startRouteGuidanceUpdate`, `0x33d88` | Parameter 0 is a two-byte big-endian component ID; parameters 1, 2, 3 have empty bodies. |
| `0x5201` | `routeGuidanceUpdate`, `0x33fd0` | Parses route state, maneuver state, road names, remaining time and display distances/units. |
| `0x5202` | `routeGuidanceManeuverInformation`, `0x34460` | Parses maneuver fields; the bridge forwards type, after-road name and driving side. |
| `0x5203` | `stopRouteGuidanceUpdate`, `0x347f8` | Component ID is stored with a native halfword store before encoding: this build emits little-endian bytes. |

The start/stop asymmetry is in this HSAE build, not a general iAP2 rule. The
subscription parser accepts the reversed stop value only if it matches the
currently active component; it does not learn a new component from a stop.

### Route fields used by the event bridge

| Parameter | Meaning | Encoding / receiver storage |
| --- | --- | --- |
| 1 | Route guidance state | One byte, object offset `0xc4` |
| 2 | Maneuver state | One byte, `0xc8` |
| 3 | Current road | NUL-terminated UTF-8, `0xcc` |
| 4 | Destination | NUL-terminated UTF-8, `0x14c` |
| 6 | Remaining time | Eight-byte big-endian integer seconds, `0x1d8` |
| 8 | Remaining distance display string | NUL-terminated UTF-8, `0x1e8` |
| 9 | Remaining distance display unit | One-byte enum, `0x268` |
| 11 | Next maneuver distance display string | NUL-terminated UTF-8, `0x278` |
| 12 | Next maneuver distance display unit | One-byte enum, `0x2f8` |

`AppleCarPlay` at `0x40aa00..0x40aa64` loads the time at event offset
`0x118` (the source structure begins at object offset `0xc0`) and divides it
into hours and minutes using integer arithmetic. The parser's use of a SIMD
register to copy those bytes does **not** make this an IEEE floating-point field.

### Maneuver fields used by the event bridge

| Parameter | Meaning | Receiver storage |
| --- | --- | --- |
| 3 | Maneuver type | One-byte enum, `0x404` |
| 4 | After-maneuver road | NUL-terminated UTF-8, `0x408` |
| 8 | Driving side | One-byte enum, `0x514` |

`AppleCarPlay` at `0x40a988..0x40a9a0` forwards these three fields. Parameter
1 is a different field and must not be used as the maneuver type.

Text builders apply a conservative 30 UTF-16-code-unit limit without splitting
supplementary Unicode characters, then encode UTF-8 for iAP2. The receiver's
meter module separately converts road text to at most 60 bytes of UTF-16LE;
that is not the encoding to send over iAP2.

## Stage 2: projected Organic Maps snapshot bridge

Implemented in the source patch under `map-patches/` and applied to the local
Organic Maps checkout. A rebuilt map application is required; the installed map
does not gain this interface just by upgrading Sailplay.

`carui` sets `SAILPLAY_NAVIGATION_EXPORT=1` for projected child processes. The
patched Organic Maps publishes only with that opt-in, under its user's
`$XDG_RUNTIME_DIR/sailplay-navigation/organicmaps-PID.json`. It does not export
normal phone launches by default. No route files are added to persistent logs.

The exporter uses an atomic `QSaveFile`, a 0700 directory and 0600 snapshot. It
includes schema version, PID, process start ticks, boot ID, app key, sequence,
boot-time update timestamp and a separate heartbeat. A one-second heartbeat
does not advance the navigation update timestamp. Normal destruction removes
the snapshot; crashes leave an expired file, which the reader rejects.

Raw active guidance includes:

- Organic Maps `CarDirection` integer, router type and roundabout exit number;
- `FollowingInfo.m_time` as integer remaining seconds;
- current/next road and destination;
- numeric next-turn and remaining distances, with explicit **Organic Maps**
  distance-unit enums (`0=m`, `1=km`, `2=ft`, `3=mi`). These are not iAP2 enums.

The source comes directly from `Routing::UpdateNavigation`, not QML text/icon
parsing. Idle, stopped, arrived and unavailable snapshots replace rather than
retain the previous guidance payload. This version does not distinguish every
recalculation or GPS-loss reason: invalid following info is `unavailable`, and
guidance without an update for ten seconds expires even if the app is alive.

`NavigationFeed` reads at most 32 files in the private directory, checks the
owning user, real executable and process start identity, rejects symlinks,
non-regular files, oversized JSON, invalid data and ambiguous concurrent sources.
Heartbeat age is limited to three seconds, and navigation age to ten seconds.
The authenticated RFCOMM worker polls once a second and logs only availability,
lifecycle state, raw turn enum and subscribed component. It still **does not
send navigation frames**: the iAP2 enum/component mapping remains a separate gate.

Validation on 2026-10-22:

- Nine Linux snapshot/reader tests and four existing RFCOMM tests passed.
- The new exporter and its standalone QtCore probe compiled for Sailfish aarch64.
- The standalone probe ran successfully as the phone session user, verifying
  opt-in, Unicode snapshot writing, heartbeat/update separation, file permissions,
  terminal-state replacement and cleanup. It did not start a map or alter services.
- At the initial stage-2 check, only the isolated exporter had been built.
  Full-application validation is recorded below; actual route/GPS updates and
  instrument navigation remain unverified.

### Packaged application validation (2026-10-22)

The complete Organic Maps application was rebuilt from local commit `5ce93a2`
with the existing Sailfish aarch64 SDK and its official RPM spec. The SDK needed
the matching `pulseaudio-devel` package for the updated upstream voice code.
`organicmaps-2026.10.22-1.aarch64.rpm` was installed over `2026.10.09-4` on the
phone after private backups of installed files, settings and bookmarks.
Offline map data was retained.

The installed `liborganicmaps.so` matched the extracted RPM payload:

```
SHA256 3236870a188a9456ded4e1a7c1b344449f2cc585cb4de1c9f20fdc5c79b1f692
```

A bounded application launch with the export opt-in produced an actual
`state=idle`, `schema=1` snapshot accepted by `NavigationFeed`, and the application
remained running. After stopping that test process, the reader rejected its
leftover snapshot. No route was started and no navigation frame was sent.

Sailplay `0.1.1-36` was also rebuilt and unpacked-verified to include the
navigation codecs, feed reader, projected-launch opt-in and updated translation
catalogs. That RPM was packaged for installation; the phone's Sailplay service
was not upgraded during this check.

## Remaining stages

1. Recover the enum meanings and remaining component/index requirements;
   compare with an iPhone navigation start/turn/recalculation/arrival trace.
2. With the patched Organic Maps installed and the updated Sailplay package,
   validate route start, live position updates, recalculation, cancellation and
   arrival snapshots. Application startup and idle-snapshot validation are complete.
3. Connect the snapshot to the authenticated, subscribed RFCOMM worker.
   Serialize sends through its existing acknowledged outgoing queue. Bound and
   coalesce pending updates; preserve turn-before-route ordering where required
   by the receiver's cached fields. Stop and expire stale state on app/session
   termination, and restore a snapshot after an accepted re-subscription.
4. Verify reception through the stock HSAE route signals and
   `sendMeterLinkInfo` command `0x1e040c`, then verify actual vehicle instrument
   rendering. A bench receiver or successful MCU method call is insufficient
   evidence of vehicle instrument output.

Send remaining duration, not phone-local absolute ETA: this HSAE meter path
adds duration to its own local clock. Incorrect receiver time can therefore
affect the displayed arrival time independently of route data.

## Tests

```
python3 -m unittest discover -s tests -p 'test_navigation_unittest.py' -v
python3 -m unittest discover -s tests -p 'test_navigationfeed_unittest.py' -v
```

These are offline codec/subscription tests, not a real navigation session.


## Instrument distance-unit correction (0.1.1-55)

Vehicle testing confirmed navigation reaches the instrument cluster, but 600 m
was displayed as 600 km. Organic Maps units (`0=m`, `1=km`) must not be reused
as iAP2 display-unit enums: this receiver expects `2=m`, `0=km`.

Read-only inspection of the saved `libHSMeterLink.so` confirms the receiver
lookup at virtual address `0x2c648`: raw units 0..4 map to internal units
`[2, 6, 0, 5, 4]`. `getGroupCarplayMsg` selects this table at `0x1d954`..`0x1d96c`
and passes the result to `sendbackNaviInfo` at `0x1dcd4`. Its small-distance
branch at `0x1bddc` accepts internal units 0/4/5 (m/feet/yard); the other branch
handles km/miles. This is ordinary objdump evidence, not a REA tool result.
The binary identity remains the one recorded above.

The sender now selects raw display unit 2 below 1000 m and 0 for kilometers,
for both next-maneuver and remaining-distance text. Numeric meter fields 10
and 7 remain unchanged. Diagnostic tx logs record normalized meter values,
display strings and raw units, allowing the next vehicle run to be checked
without logging route names. Tests cover 600 m, the 999/1000 m boundary,
kilometers and imperial-input normalization. Corrected cluster rendering still
requires a subsequent vehicle test.
