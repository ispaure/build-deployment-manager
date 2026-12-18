# Test, build and deliver Logistics

Use this guide for a registered Logistics checkout. Check the path in the project
picker, especially when you have more than one worktree. The checkout supplies
the available presets, test suites, execution hosts and release gates. Use
**Project settings…** for its interpreter, SDKs and signing setup, and
**Project settings… → Test connections…** to prepare a verification plan.
Use [host capabilities](hosts.md) to choose where the work can run.

## Choose the work

| Goal | In Choose work |
| --- | --- |
| Check a change | Choose a validation preset or **Run checks**. Select the platforms and their hosts. Use a named suite or focused pattern where the selected operation offers it. |
| Build a local artifact | Choose **Build only** where the Build operation is available. For a project-defined package with its own gates, use **Project operation** and choose the declared operation. |
| Send builds to testers | Choose **Prepare and deliver**, then select Firebase for Android or TestFlight for iOS. Check each provider's tester group and the shared tester message where offered. |
| Install on development devices | In **Delivery → Dev devices**, select Android or iPhone/iPad delivery, then check each intended recipient. |
| Run on GitHub or publish a source release | Select the declared hosted backend or source release destination and review its source and gate requirements. Production store submission is shown as unavailable. |

**Current files** can be captured for local builds, device packages, Firebase and
TestFlight. GitHub-hosted execution requires committed source. A GitHub source
release also requires a clean checkout matching the selected commit. **Latest
commit** excludes working-tree edits from the selected source. Review the exact
commit or snapshot before starting.

For tester delivery, use [Delivery setup](delivery-setup.md) to find app and group
identities. The reviewed plan states which deliveries or GitHub actions Start
authorizes. Each destination waits for its own required checks and verified
artifacts. A focused test pass covers only that selection. Release packages follow
the full project gate policy.

## Install on selected devices

Use the configured Mac build environment for local device delivery. Select each
recipient by Android hardware serial or iOS UDID. **Reload** rereads saved
metadata. **Add ID** adds an exact recipient to the current selection. See
[shared device lists](configuration-files.md#add-or-rename-a-shared-device) to
keep it available across projects.

- **Debug** is the default. It prepares a separate development app.
- **Release** uses the signed Firebase APK on Android or a device export from
  the shared iOS Release archive. It uses the release signing setup and gates.

A device-only workflow may allow optional checks to be omitted. Check the plan
for the tests and package steps it actually requires. Review the exact package
and recipient for each install. Logistics installs in place and checks device
and signing identity. A mismatch stops the install.
The app then stays closed unless the device's **Open after install** setting is
Yes (see [shared device lists](configuration-files.md#add-or-rename-a-shared-device)).

If a paired Android device changes its Wireless debugging endpoint, use its
current **IP address and port**, separate from its hardware serial. The
connection override uses the serial as its key, for example
`{"LabPhone42":"192.0.2.12:37001"}`. For a supported install retry, enter the
updated endpoint in **Retry device install…**. Logistics saves it after
verifying device and signing identity. Wireless debugging must already be
enabled and paired. See [retry and reconciliation](workflows.md#recover-or-continue).

## Find what failed

Open **Summary**, then the failing step or test. Use the first recorded failure
and its prerequisite chain to decide whether you have a check failure, missing
host setup or an uncertain delivery. Before replaying an upload or install with
an uncertain outcome, check the target's actual state. Where advertised,
**Prepare delivery from saved run…** creates a new plan from eligible retained
inputs and new recipients.

For scripts, discover exact operation, suite, backend and destination IDs using
[the CLI](cli.md#discover-the-checkout-and-its-work). For adapter changes and
compatibility testing, see [Trace a Logistics workflow](../development/logistics-integration.md).

[User guide](user.md)
