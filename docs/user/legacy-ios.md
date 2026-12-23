# Older iPhones and iPads

Current Xcode leaves devices that stop at iOS 16 or earlier behind in three ways:

- `devicectl` (CoreDevice), which the Manager uses to install apps, only manages iOS 17 and later.
- Xcode 16 and later no longer debug on those systems, and Apple documents iOS 15 as
  their lowest deployment target. Apps built with Xcode 26.4 and later have been
  reported to crash at launch on the A7 and A8 chips that end at iOS 12.
- That older Xcode no longer opens on a current macOS.

The Manager covers them with three pieces. A project declares one command step that calls
`mac_guest build-ios`; see [project integration](../development/project-integration.md#builds-with-an-older-xcode).

| Piece | Module | What it does |
| --- | --- | --- |
| macOS build machine | `mac_guest` | Owns a Parallels macOS 14 guest with Xcode 15.4 and builds there, unsigned. `build-ios` also signs and checks the app. |
| Host signing | `apple_resign` | Signs that build on this Mac with the project's Apple signing settings. |
| USB transport | `legacy_ios` | Installs the app and copies files into its Documents over USB. |

## Set up or recreate the macOS build machine

Xcode 15.4 is the last version that supports iOS 12 as a deployment target and for
debugging, and it needs macOS 14 Sonoma. The Manager owns one dedicated guest for it,
**Build Deployment Manager (macOS 14)**, in the checkout's `VM/` folder, like its Linux
and Windows [test machines](virtual-machines.md). Its receipt `VM/macos.json` binds the
guest's Parallels UUID and bundle, and records the media that recreate it.

One command creates the guest, or recovers it, and does every step that needs no person.
Run it again after each step it asks you to do; it skips what is already done:

```sh
.venv/bin/python -m build_manager.mac_guest setup
```

1. **First run:** it downloads Apple's macOS 14.6.1 restore image into `VM/media/` (about
   15 GB) and checks its SHA-256. It creates the guest with 8 CPUs and 16 GB of memory,
   starts it, and opens its window. Use `--ipsw PATH --sha256 HEX` for another macOS 14
   image.
2. **In the guest's window (about 5 minutes):** finish Setup Assistant. Skip the Apple
   Account, which macOS guests on Apple silicon do not support. Create the account
   `builder`; any password will do. Then turn on **System Settings › General › Sharing ›
   Remote Login**.
3. **Authorize the Manager:** `.venv/bin/python -m build_manager.mac_guest connect`. Type
   the `builder` password at the two prompts, within two minutes of each, because the
   guest closes a login left waiting longer. The first prompt authorizes the Manager's SSH
   key, `VM/macos-ssh`, which it creates if needed. The second gives the account
   passwordless `sudo` through `/etc/sudoers.d/builder`. That suits a dedicated build guest
   that only this Mac can reach, and lets the Manager accept Xcode's license itself.
4. **Xcode:** download `Xcode_15.4.xip` from
   [Apple's downloads](https://developer.apple.com/download/all/?q=Xcode%2015.4), signed in
   to an Apple Developer account. Then run
   `.venv/bin/python -m build_manager.mac_guest setup --xcode-xip ~/Downloads/Xcode_15.4.xip`.
   It checks Apple's signature and keeps a clone in `VM/media/`, which takes no extra space
   on APFS. It installs Xcode in the guest, accepts its license, finishes its first launch
   and downloads its iOS platform (about 7 GB; Xcode 15 and later build for no iOS
   destination until it is there). This takes about 30 minutes.
5. `setup` ends with `"ready": true`, the guest's macOS, Xcode and iOS SDK versions.

To recreate a lost or broken guest, delete it in Parallels (or its bundle in `VM/`) and
run `setup` again. It recreates the guest from the recorded restore image, then asks for
steps 2 and 3. Then it reinstalls Xcode from the recorded archive. The address comes
from Parallels' DHCP lease for the guest's MAC address. The SSH host key is pinned under
a fixed name in `VM/macos-known_hosts`, so a renumbered guest needs no new configuration;
`connect` pins a recreated guest's new key.

Other commands: `status`, `start`, `stop`, `console` (the guest's window), `install-xcode
XIP` and `prepare-xcode` (repeat the Xcode steps alone). Builds start a stopped guest
themselves, and resume a suspended one.

If Parallels cancels a start or resume, the Manager asks again after 15, 45 and 90
seconds. When the guest's `parallels.log` shows that Parallels cannot restore its
suspended state, as after Parallels quit while suspending it, the build fails at once
and names the reason: retrying cannot help. Discarding that state loses what was in the
guest's memory and keeps its disk. Run `prlctl stop UUID --drop-state`, or start the
guest in Parallels Desktop and choose to discard, then resume the run.

The guest never holds a signing identity or an Apple Account: builds there are always
unsigned, and the host signs them. Parallels cannot pass USB devices to macOS guests on
Apple silicon, so devices stay connected to the host.

## Prepare the USB transport (once)

Install pymobiledevice3 as an isolated tool: `uv tool install pymobiledevice3`. The
Manager finds it on `PATH`, in `~/.local/bin`, or at the path in
`BUILD_MANAGER_PYMOBILEDEVICE3`.

## Add a device

1. Connect the device to this Mac by USB, unlock it and choose **Trust This Computer**.
2. Run `.venv/bin/python -m build_manager.legacy_ios list` to read its UDID. Older
   devices have 40-digit UDIDs.
3. Xcode cannot register these devices with the team. Add the UDID once at
   [Apple Developer › Devices](https://developer.apple.com/account/resources/devices/add).
   Until then, the project's Apple signing status names the device and this page.
4. Add the device to the project's iOS devices with its UDID, as for any other device.
   The next build refreshes the development profile so that it covers the device.

## Install and use

Deliveries to the **iPhone / iPad** destination choose the transport per device.
CoreDevice is used when it reaches the device. Otherwise the USB transport is used if
the device is connected by USB and runs iOS 16 or earlier. The install receipt records
`transport: legacy`. The Manager checks the app's `MinimumOSVersion` against the
device's iOS version before it installs.

**Open after install** is not available for these devices: launching an app from the Mac
needs a debugger that current Xcode no longer has for them. Open the app on the device
instead.

[User guide](user.md)
