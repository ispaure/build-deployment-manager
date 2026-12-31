# Waits and pending installs

A delivery often spends minutes waiting on something that isn't this Mac: an
iPhone that has to be unlocked, a phone that is asleep or off Wi-Fi, or App
Store Connect processing an upload. This page says what the Manager does
while a run waits like that, and how to finish an install that couldn't
happen because the device wasn't there.

## While a run waits on a device or App Store Connect

An install that waits for someone to unlock or wake a device, and a TestFlight
upload that waits for Apple to process the build, hold none of this Mac's
work slots while they wait:

- **Other runs go ahead.** The waiting step gives back its `device` or `io`
  slot and its device's lock, so another project's build, test or install
  isn't queued behind it. It takes them back when the device answers or the
  build is processed. If they're busy then, it waits its turn, and that wait
  doesn't count against the step's timeout.
- **The rest of the run goes ahead.** The waiting step doesn't count toward its
  run's `max_workers`, so steps that don't depend on it start beside it: an
  install on another device, the TestFlight upload while a phone waits, or
  the other way round.
- **The queue shows it.** `build-manager queue` lists these steps under
  `idle_steps` with their project, step, reason and how long they've waited.
  They aren't counted in any class's `running` slots, and they add nothing to
  the load that decides `allowed_now`.
- **One copy per device at a time.** Two installs to the same device can wait
  for it together, but only one copies at once. A copy whose connection
  dropped keeps the device until it comes back, so nothing else lands on it in
  between.

A Firebase upload is one command that uploads and waits for processing, so it
keeps its `io` slot until it ends.

## When a device isn't there

If a device can't be reached, or stays locked past the wait the run allows,
nothing is installed on it. The run finishes its other work, then ends with:

- `status`: `failed`, as before, so scripts and exit codes are unchanged.
- `outcome`: `install_pending` when those installs are all the run fell short
  by. The build passed.
- `pending_installs`: one entry per device, with `step`, `device`, `label`,
  `reason` (`unreachable`, `not_unlocked_recently` or
  `not_unlocked_since_boot`), `action` and the `next_actions` that finish it.

Home shows such a run as **Completed\* · install pending ·** followed by the
devices, not as a failure, and its run summary's badge reads **Passed\***. A
run whose checks failed, or whose install failed with an unknown outcome, is
still a plain failure. See [build passed, delivery incomplete](workflows.md#build-passed-delivery-incomplete).

To keep runs short, start deliveries with `--device-wait 0` (the command line's
default). A locked phone then ends its step at once, and you install later.

## Install pending builds later

```bash
build-manager install-pending
```

This lists pending installs from the last 72 hours across every registered
project. Add `--device DEVICE_ID` for one device or `--project PROJECT` for one
project, and `--hours N` (1–720) to look further back. For each project and
device, the newest delivery decides: once a later run installed on that
device, or tried and failed for another reason, an older pending install is
left alone.

```bash
build-manager install-pending --device 00008130-001C30122612001C --confirm
```

With `--confirm`, each pending install runs as its own saved run, **Install
pending build**, in the project's results. It installs exactly the package
the original run named, on the same device, after checking that package
again. It never opens the app, even if the device's catalog entry says to.
`--device-wait SECONDS` lets each install wait for an unlock. The result lists
each one as `installed`, `pending` (still away, so still pending) or `failed`,
with its run, and what's still pending.

```bash
build-manager install-pending --confirm --watch --watch-minutes 120
```

`--watch` keeps the command running. About once a minute it checks the devices
with pending installs and installs each one as soon as its device is
reachable and unlocked. A device that's still away isn't tried again for 15
minutes. The command ends when nothing is pending or the time is up; press
Ctrl-C to stop it sooner. The Manager has no background service, so nothing
installs unless you start this.

You can also finish one run's installs with `resume RUN --confirm`, which
reruns its connection and install steps, or prepare a separate retry with
`retry-device RUN --step INSTALL_STEP`. Both work while the run's prepared
workspace is still on this Mac.

[User guide](user.md) · [CLI](cli.md) · [Workflows and recovery](workflows.md)
