# RU-SAR snapshot-based AT-SPI WebDriver (experimental)

This separate variant adapts KDE `selenium-webdriver-at-spi` at upstream commit
`4199d3ea3ccdcaa175b5a06ed3ad8f1af498f38a`. The original authorship and
SPDX notices remain in the source files. The modified driver and support
modules are AGPL-3.0-or-later; see [the license](AGPL-3.0-or-later.txt) and
[source provenance](source-provenance.json). The MIT-licensed RU-SAR test
framework is an independent client communicating over WebDriver/HTTP.

This variant attaches to a pre-existing worker on a private AT-SPI bus and
serves WebDriver on loopback with bearer authentication. It uses the RU-SAR
Avalonia provider's `org.a11y.atspi.Cache.Avalonia.GetSnapshot` method for
element discovery. A standard AT-SPI provider alone is insufficient. The
server uses one snapshot per request and revalidates selected elements; its
optional `--diagnostics maximum` enables additional diagnostics.

These are source files for review, not a ready-to-run distribution. Startup
requires a private configuration, compatible OS and Python dependencies, and
a validated component-only `source-offer` whose files match the installed
component. The source-offer and dependency source/relink audit are not complete
for release; no packaged binary or universal platform support is claimed.
`requirements-semantic.txt` records upstream constraints, not a lockfile.

`bulk_snapshot_tests.py` exercises protocol logic using test doubles; it does
not verify a real GUI or native AT-SPI stack. Run it from this directory with
`python -B bulk_snapshot_tests.py` in a compatible Python environment.

The original private-scope fork remains available at the repository root.
The patches here document the adaptation; they are not automatically applied
to the root variant. The planned experimental release version is
`0.1.0-rusar.1` and no release is published yet.
