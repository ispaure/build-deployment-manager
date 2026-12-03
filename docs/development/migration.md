# Settings storage and migration

The [configuration file guide](../user/configuration-files.md) lists the active
on-disk layout. The Manager owns registration, persistence and shared references.
Projects own profile schema, validation, guarded identities and effective
settings. The bridge supplies the stable registration's profile path.

## Private settings layers

Effective values use their declared sources and carry origin metadata. For
fields eligible for all layers, precedence runs from tracked defaults through
selected account, selected machine, checkout profile, documented environment
value and one-run override. Projects define which fields may use each source.
Guarded identities remain fixed. Shared accounts offer protected helper,
environment-name or file references. Projects decide where credentials apply,
and they own release destinations and signing policy.

The shared device catalogs store exact IDs and display names. The bridge
merges them with adapter choices for supported mobile recipient fields. The
project still validates the selected recipient and actual connection. Account
bindings use the descriptor project ID. Profiles, remembered choices and
private presets belong to individual registrations.

## Read older data

Initial conversion stages the configuration tree under its writer locks. The
named projects conversion keeps registration IDs, selection, presets and
profiles, including those for unavailable checkouts. It can read descriptors
to seed device labels without importing adapters. Once published, the new
tree is authoritative. The old top-level files remain snapshots for recovery
with the old Manager version.

Registry writes publish atomic files. Adding publishes the registration file
before adding it to the index. Removal drops index membership while keeping
the project's private folder. A checkout move through Locate preserves its ID.
For an adapter-controlled field reset, see [Project settings](project-integration.md#project-settings).

An explicit legacy import validates the source and records a checksum before
publishing private settings. Repeating an unchanged import is safe. Changed
input needs an explicit decision about which copy is authoritative.

Schema 1 plans and results remain readable at their recorded paths. Unsupported
future schemas stop before execution. Loading an older plan keeps its original
approval requirements. Resume verifies the immutable plan and evidence and may
require explicit engine review. Preserve the original recorded paths and
artifact identities when changing where new runs are written.

[Developer guide](development.md)
