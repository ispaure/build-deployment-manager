# Use Build Deployment Manager

## Run your first check

Complete [setup](setup.md) and use a trusted checkout with a configured local test
backend. A focused check gives you a short path from selection to a saved result.

1. The window opens on **Home**. Select your checkout in the project list. To register a new one, use **Add project…** (or **+** beside the project search), inspect the checkout preview and add it.
2. Select **New run…** and choose **Custom run**, or double-click the project. The run opens in its own window.
3. In **Choose work**, select a check preset or choose **Custom run → Run checks**. Select the local platform. If the project offers a named suite for this operation, pick the smallest one that covers your change.
4. Select **Next: review plan**. Confirm the checkout, source revision, host and ordered steps. The project may capture a source snapshot during this step.
5. Select **Run reviewed plan**. In **Progress & results**, open **Summary** for the outcome and **Tests** for individual cases when the project provides a structured report. Use **Open results folder…** to find the saved evidence.

A focused pass covers the selected checks. A release follows the project's
full gate policy. Use **Build only** to produce an artifact without delivery
or **Prepare and deliver** to select destinations and review their prerequisites.

## Find the right guide

| Task | Guide |
| --- | --- |
| Install and register a project, or repair its tools | [Setup](setup.md) |
| Choose work, manage presets, navigate results or change settings | [Guided UI](guided-ui.md) |
| Resume saved work, retry an install or clean up storage | [Workflows and recovery](workflows.md) |
| Finish installs a locked or absent device missed, or see what a waiting run holds | [Waits and pending installs](device-waits.md) |
| Run a check, package or deliver Logistics | [Logistics workflows](logistics.md) |
| Automate from a terminal | [CLI](cli.md) |
| Deliver every project that changed since its last delivery | [CLI › fleet](cli.md#deliver-every-project-that-moved-on) |
| Check which hosts can run a target | [Host capabilities](hosts.md) |
| Configure Firebase, TestFlight, GitHub or signing | [Delivery setup](delivery-setup.md) |
| Set up Google Play internal testing for Android testers | [Google Play setup](google-play-setup.md) |
| Edit shared device lists or back up Manager settings | [Configuration files](configuration-files.md) |
| Build shared submodules at the newest commit of their branch | [Keep shared submodules current](submodule-updates.md) |
| Prepare a dedicated Fedora or Windows guest | [Test machines](virtual-machines.md) |
| Build for and install on iPhones and iPads on iOS 16 or earlier | [Older iPhones and iPads](legacy-ios.md) |
| Look up a term such as hold, gate or receipt | [Glossary](glossary.md) |

[Documentation home](../docs.md)
