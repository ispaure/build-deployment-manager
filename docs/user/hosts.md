# Host capabilities

The Manager runs on desktop hosts. Your project's descriptor and installed
tools determine which target and backend combinations are offered. Read the
reported blocker when a backend is unavailable or unconfigured, then fix it or
select another declared backend explicitly.

| Manager host | Local targets with supported project tools |
| --- | --- |
| macOS | macOS, iOS and Android. The Android emulator requires matching SDK/JDK, a native guest image ABI and working hardware acceleration. |
| Linux | Native Linux. Local Android emulator execution is unavailable, including on x64. |
| Windows | Native Windows. Local Android emulator execution is unavailable, including on x64. |

Android local testing has its supported path on macOS. For a hosted Android
backend, use the project's declared GitHub workflow where available. Hosted
execution has separate source and runner requirements. Dedicated Fedora and
Windows guests via Parallels are configured from macOS. See
[test machines](virtual-machines.md).

On POSIX, adapter supervision needs the system `ps` utility with process ID,
group and state output. On a minimal Fedora host it comes from `procps-ng`.
If the Manager cannot use process inventory, repair the host before retrying
project actions.

If Apple simulator tooling times out, check the reported process and restore
the host's ability to run the selected tools before trying again. Repeatedly
starting simulator commands can leave the original operation unresolved.
Use [workflow recovery](workflows.md#recover-or-continue) for interrupted runs.

[User guide](user.md)
