# Use Build Deployment Manager

## Run your first check

Complete [setup](setup.md) and use a trusted checkout with a configured local test
backend. A focused check gives you a short path from selection to a saved result.

1. In a run tab, select your checkout. To register a new one, use **Add project…** above the run tabs, inspect the checkout preview and add it.
2. In **Choose work**, select a check preset or choose **Custom run → Run checks**. Select the local platform. If the project offers a named suite for this operation, pick the smallest one that covers your change.
3. Select **Next: review plan**. Confirm the checkout, source revision, host and ordered steps. The project may capture a source snapshot during this step.
4. Select **Run reviewed plan**. In **Progress & results**, open **Summary** for the outcome and **Tests** for individual cases when the project provides a structured report. Use **Open results folder…** to find the saved evidence.

A focused pass covers the selected checks. A release follows the project's
full gate policy. Use **Build only** to produce an artifact without delivery
or **Prepare and deliver** to select destinations and review their prerequisites.

## Find the right guide

| Task | Guide |
| --- | --- |
| Install and register a project, or repair its tools | [Setup](setup.md) |
| Choose work, manage presets, navigate results or change settings | [Guided UI](guided-ui.md) |
| Resume saved work, retry an install or clean up storage | [Workflows and recovery](workflows.md) |
| Run a check, package or deliver Logistics | [Logistics workflows](logistics.md) |
| Automate from a terminal | [CLI](cli.md) |
| Check which hosts can run a target | [Host capabilities](hosts.md) |
| Configure Firebase, TestFlight, GitHub or signing | [Delivery setup](delivery-setup.md) |
| Set up Google Play internal testing for Android testers | [Google Play setup](google-play-setup.md) |
| Edit shared device lists or back up Manager settings | [Configuration files](configuration-files.md) |
| Prepare a dedicated Fedora or Windows guest | [Test machines](virtual-machines.md) |

[Documentation home](../docs.md)
