# Dedicated Fedora and Windows test machines

Use a macOS host with Parallels. Open **Manager settings → Test machines…** to see the
Manager's shared test machines; projects pick their Windows and Linux machine
from this list in **Project settings…**. Add any Parallels VM there. To create
or prepare the Manager's own dedicated guests, choose **Dedicated machines…**,
select the Manager checkout and choose Linux or Windows. Work only with a dedicated
Manager-owned guest. A receipt binds its Parallels UUID and bundle path;
a same-named guest alone is insufficient. Guest disks, media, private login
material and receipts live in the checkout's ignored `VM/` directory.

## Create, initialize and check readiness

1. Choose **Create or recover**. It reuses the owned guest or recorded bundle when possible. If an initialized bundle is missing, recreation depends on the recorded checksum-verified media.
2. Open **Installation and advanced permissions** and use vendor media and its SHA-256. Choose the appropriate setup route below.
3. Start the guest, complete OS and tool setup, then choose **Check readiness**. Use **Open console** for installation or desktop interaction. Readiness checks the running guest's OS, architecture, Python and Git.
4. In **Project settings…**, choose the ready guest for the relevant backend. Supporting projects can suggest the dedicated guest from its receipt. An explicitly saved guest selection takes precedence.

| Guest | Setup route |
| --- | --- |
| Fedora ARM64 | Use **Initialize Fedora cloud image** with a verified cloud qcow2 on a new, stopped guest. It requires `qemu-img`, Parallels disk tools and `hdiutil`. Use **Verify and attach installer** for manual ISO setup. [Fedora Cloud images](https://fedoraproject.org/cloud/download/) |
| Windows ARM64 | Use **Initialize fresh Windows guest** with the verified ISO and a stopped, never-started guest. Automated setup partitions the new disk and provisions its dedicated interactive account. Use **Verify and attach installer** for manual setup. [Windows 11 Arm64 media](https://www.microsoft.com/en-us/software-download/windows11arm64) |

Allow space for expanding disks. Each Windows run prepares its own tool
folder in the guest; the next preparation removes older idle ones and keeps
the two newest. An expanding disk does not shrink by itself: shut the guest
down and run Parallels' **Reclaim disk space** to give freed space back to this
Mac. Keep the recorded media and private setup
files if you need to recreate the guest later. A file in `VM/media` can be a
symlink, for example into a backed-up `local/` folder: the Manager reads the image
through it and verifies its SHA-256 as usual.

**Shut down** has the guest's own system shut it down cleanly, then waits up to
5 minutes for Parallels to report it stopped. A Linux or Windows guest with guest
commands allowed is told to power off from inside (`systemctl poweroff`,
`shutdown /s /t 0`). The macOS build machine is shut down over the Manager's SSH
connection. Only a guest the Manager can't reach that way gets Parallels' ACPI
request. That request is the fallback because it isn't reliable for these guests:
a Linux desktop session keeps the power-button press for itself, and Parallels
then powers the guest off by force after 120 seconds. A macOS guest at its login
window only wakes its display. A guest that hasn't stopped after 5 minutes is
reported and left running. The Manager never forces a guest off or discards its
saved state. The same shutdown from a terminal, from the Manager checkout:
`python -m build_manager.vm linux stop --checkout .` (or `windows`), and
`python -m build_manager.mac_guest --checkout . stop`.

## Enable guest commands when needed

New guests start isolated. **Allow guest test commands…** requests explicit
approval to allow Parallels guest commands while keeping host sharing disabled.
Windows filesystem tests that need symlinks require **Allow Windows filesystem
tests…**. Keep that approval record with the checkout's VM metadata.

On a Manager-provisioned Windows guest, **Start** or **Check readiness** can
restore the dedicated interactive sign-in if it is missing. A new sign-in can
require a restart of that owned guest. Use the account you configured for a
manually installed guest.

## macOS build machine

The Manager also owns a macOS 14 guest with Xcode 15.4, for apps that must still run on
iOS 12 to 16. It is set up and recreated from the terminal with
`python -m build_manager.mac_guest setup`; its receipt is `VM/macos.json`. See
[older iPhones and iPads](legacy-ios.md).

## Inspect from the terminal

Use the Manager interpreter and the exact checkout path.

```sh
.venv/bin/python -m build_manager.vm --help
.venv/bin/python -m build_manager.vm linux status --checkout /path/to/build-deployment-manager
```

Readiness is a setup check. Actual project, GUI and Android acceptance need
their own workload results. See [host capabilities](hosts.md) and
[validation](../development/validation.md).

[User guide](user.md)
