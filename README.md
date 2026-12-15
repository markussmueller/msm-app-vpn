# msm-app-vpn

Send only the Mac apps you choose through NordVPN. Everything else stays on your normal network.

NordVPN's Mac app is all or nothing: connected, the whole Mac goes through the VPN. I wanted one app to appear in the US while the rest of the Mac stayed at home, with the subscription I already pay for. This is a single Python script that sets that up with [sing-box](https://github.com/SagerNet/sing-box) and NordVPN's WireGuard servers.

```
msm-app-vpn test-link    # prove the NordVPN link works (no admin rights)
msm-app-vpn install      # start the background job (asks for your password once)
msm-app-vpn status       # where do the chosen apps and the rest exit?
msm-app-vpn off          # all apps on the normal line (no password)
msm-app-vpn on           # the chosen apps through NordVPN again
```

It is not made by or affiliated with NordVPN.

## How it works

sing-box runs as a root background job (a LaunchDaemon called `msm.app-vpn`) and owns a virtual network device (TUN). The Mac sends its internet traffic to that device. sing-box looks at which program opened each connection:

```
                         ┌──────────────────────────┐
  ChatGPT.app ──────────►│                          │──► WireGuard ──► NordVPN (US) ──► internet
  (and its helpers)      │  sing-box (root, TUN)    │
                         │  rule: process path      │
  every other app ──────►│  inside a chosen .app?   │──► your normal connection ──────► internet
                         └──────────────────────────┘

  home network, Tailscale, link-local, multicast: never enter the TUN device at all
  DNS: unchanged, your normal resolver answers
```

- **The rule.** A connection matches when the program's path on disk starts with one of your app bundles, for example `/Applications/ChatGPT.app/`. Helper processes that live inside the bundle match too.
- **The VPN link.** sing-box speaks WireGuard itself (in userspace) to NordVPN. The script asks NordVPN's public API for the three servers it recommends in your country right now, and sing-box's `urltest` group keeps using one that answers.
- **Everything else** leaves through the normal connection, unchanged apart from passing through sing-box.
- **Private ranges are excluded** from the TUN device: `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `100.64.0.0/10` (Tailscale), multicast, and the IPv6 equivalents. Your printer, NAS and Tailscale work as before, also from the chosen apps.
- **The NordVPN app stays disconnected** while you use this. When you do want the whole Mac on the VPN, connect it as usual: this steps aside by itself (see below).

## What you need

- A Mac with macOS and `/usr/bin/python3` (it comes with the Xcode Command Line Tools: `xcode-select --install`). The script uses only the standard library and runs on Python 3.9.
- [Homebrew](https://brew.sh) and sing-box: `brew install sing-box`. Tested with sing-box 1.14.9 on macOS 27.2.
- A NordVPN subscription and its WireGuard (NordLynx) private key. The next section shows how to get it.
- An administrator password, for `install`, `uninstall` and `restart`.

## Set it up

### 1. Get your NordVPN WireGuard key

NordVPN does not show the WireGuard key in its apps. You can fetch it with an access token. This route is documented by the community, not by NordVPN, so it may change.

1. Sign in to your Nord Account in a browser and open **NordVPN → Manual setup**.
2. Create an **access token**. Nord sends a code to your email first. Pick the 30-day expiry: you use the token once.
3. Ask the API for your credentials:

   ```bash
   curl -s -u token:YOUR_TOKEN https://api.nordvpn.com/v1/users/services/credentials
   ```

   The JSON answer has a field `nordlynx_private_key`. That is the key: 44 characters ending in `=`.

4. Store the key where the script can read it. Either in the macOS Keychain (or any password manager with a command line tool):

   ```bash
   security add-generic-password -s nordvpn-wireguard -a "$USER" -w 'THE_KEY'
   ```

   or in a file only you can read:

   ```bash
   mkdir -p ~/.config/msm-app-vpn
   printf '%s\n' 'THE_KEY' > ~/.config/msm-app-vpn/private-key
   chmod 600 ~/.config/msm-app-vpn/private-key
   ```

The token is not needed after this. You can delete it in the Nord Account.

### 2. Get the script

```bash
git clone https://github.com/markussmueller/msm-app-vpn.git ~/msm-app-vpn
mkdir -p ~/.local/bin
ln -s ~/msm-app-vpn/msm-app-vpn ~/.local/bin/msm-app-vpn
```

Keep the clone in a folder only you can write to: `install`, `uninstall` and `restart` run this script once through `sudo`.

### 3. Write the settings

`~/.config/msm-app-vpn/settings.json`:

```json
{
  "country": "US",
  "servers": 3,
  "apps": ["/Applications/ChatGPT.app"],
  "key_command": ["/usr/bin/security", "find-generic-password", "-s", "nordvpn-wireguard", "-w"]
}
```

| Setting | Meaning | Default |
|---|---|---|
| `country` | Two-letter ISO code of the NordVPN country, for example `US`, `GB`, `DE`. | `US` |
| `servers` | How many recommended servers to keep in the pool. | `3` |
| `apps` | Paths of the `.app` bundles that go through the VPN. | `["/Applications/ChatGPT.app"]` |
| `key_command` | A command (as a list) that prints the private key. | none |
| `key_file` | Used when `key_command` is empty: a file holding the key, mode 600. | `~/.config/msm-app-vpn/private-key` |

Without a settings file the defaults apply.

### 4. Test the link, then install

```bash
msm-app-vpn test-link
```

This needs no admin rights. It starts sing-box as a temporary local proxy on `127.0.0.1`, sends one request through the NordVPN link and one through your normal line, and prints where each one exits. If the link exits in your chosen country, it says `ok`.

Disconnect the NordVPN app, then:

```bash
msm-app-vpn install
```

The script fetches the servers, writes and checks the sing-box config, then asks for your password once through `sudo` to install the background jobs. After that it runs `status`, and tries again for a little while if the link is not up yet. If the check never passes, it removes the background jobs again, so a failed install never leaves your network half broken.

Quit and reopen the chosen apps once, so their connections start fresh through the new route.

## Check it

```bash
msm-app-vpn status
```

Shows whether the job is running, where the rest of the Mac exits, where the chosen apps exit, how many processes of each chosen app match the rule, and whether plain IPv4 TCP still works. It ends with `ok` or `NOT ok`. For the chosen apps it asks through a second copy of sing-box that the rule treats as a chosen app, so it needs no admin rights.

```bash
msm-app-vpn doctor
```

Checks the installed files: the binaries, the launchd jobs and the switch script still match the sha256 hashes taken at install, owners and modes are right (the switch folder belongs to you), the job is not running while the NordVPN app is connected, and the Mac did not gain IPv6 since the install. It also prints the last lines of the log.

```bash
msm-app-vpn render
```

Prints the sing-box config the script would install, with the key replaced by `PRIVATE-KEY-NOT-SHOWN`. `msm-app-vpn print-jobs <folder>` writes the two launchd jobs and the switch script there, as `install` would, so you can read them first.

The tests for the switch script run without admin rights, against a temporary folder and a fake `launchctl`: `/usr/bin/python3 -m unittest discover -s tests`.

## Switch it off and on

```bash
msm-app-vpn off    # Off: all apps use the normal line, also after a restart
msm-app-vpn on     # On: ChatGPT exit in US
```

Neither needs your password. **Off** means every app, the chosen ones included, uses your normal connection, and it stays off after a restart until you switch it on again. **On** starts the background job again. Each waits until the change has happened (at most 20 seconds) and says so in one line.

How it works without a password: `install` adds a second root job, `msm.app-vpn-switch`, and a folder that belongs to you, `/Library/Application Support/msm-app-vpn/switch/`. `off` puts an empty file called `off` in that folder; `on` removes it. Whenever the folder changes (and at startup, when the network changes, and every ten seconds), the switch job stops and disables the VPN job while that file exists, or enables and starts it while it does not (unless the NordVPN app is connected, see the next section). From your folder it reads nothing but whether that one path is a plain file, and it ignores symlinks and folders. Its script and job are root-owned, and `doctor` checks their hashes.

For a menu bar switch or a script, `status` has two short forms:

```bash
msm-app-vpn status --line   # On · ChatGPT exit in US  /  Off · all apps on the normal line  /  Paused · …  /  Problem · …
msm-app-vpn status --json   # state (on, off, paused, broken, not-installed), apps, country, where each side exits, IPv4
```

Both exit 0 when it is on and working, deliberately off, or paused for the NordVPN app, with the normal line working. If you installed before the switch existed, `on` and `off` say «run msm-app-vpn install once to add it».

## Using the NordVPN app for the whole Mac

Sometimes you want every app on the VPN. Connect in the NordVPN app as usual; you don't need to switch this off first.

While the NordVPN app's tunnel is up, the switch job keeps the VPN job stopped, so the two never steer the routes at the same time. It notices within a few seconds (it looks when the network changes, and every ten seconds), and starts the VPN job again a few seconds after you disconnect the NordVPN app, if you had it switched on. Your on/off choice stays as it was: a pause is not an `off`, and after a restart the Mac follows the same rules.

```bash
msm-app-vpn status --line   # Paused · NordVPN app is connected, whole Mac on the VPN
msm-app-vpn on              # On: paused while the NordVPN app is connected; starts when it disconnects
```

It counts the NordVPN app as connected from «Connecting» until it is fully «Disconnected», so it steps aside before NordVPN takes over and comes back only once NordVPN has let go. It asks macOS (`scutil --nc list`) for the state of every VPN service whose name or app id contains «NordVPN», so it works for each protocol the app offers (NordLynx, OpenVPN, IKEv2). Other VPNs, such as Tailscale, don't pause it. While paused, the chosen apps go out with everything else, through the NordVPN app.

## Change or remove

- **Other apps, another country, another key:** edit the settings and run `msm-app-vpn install` again. It replaces the running setup.
- **Restart the job** with the same config: `msm-app-vpn restart`.
- **Remove everything** the install created, both jobs included: `msm-app-vpn uninstall`. Your settings and key file in `~/.config/msm-app-vpn` stay.

Each of these, and `on` and `off`, interrupts the Mac's network for a moment while the TUN device comes up or goes away. `install` always switches it on.

## Safety notes

- **Root runs only root-owned copies.** Homebrew's folders are writable by your user account. A root job that ran sing-box from there could be swapped out by any program running as you. So the install copies sing-box to `/Library/Application Support/msm-app-vpn/bin`, owned by root, and the job runs that copy.
- **The key stays private.** The config holding it is root-only, mode 600. The script never prints the key; `render` and `status` don't show it, and `installed.json` holds no secrets.
- **`doctor` notices changes.** It compares the installed binaries and the launchd job with the sha256 hashes recorded at install.
- **A failed install undoes itself**, as described above.
- **Outside services the script talks to:** `api.nordvpn.com` (servers and their public keys), `www.cloudflare.com/cdn-cgi/trace` (to see where a request exits) and, from sing-box, `www.gstatic.com/generate_204` (to pick a working server).

## Limits

- **If the VPN link drops, the chosen apps go offline.** While the job runs, they never fall back to your normal line.
- **If the job itself is stopped (or switched off), the chosen apps use your normal line.** macOS can only block one app's traffic with a signed network extension, which this is not.
- **DNS lookups use your normal resolver**, also for the chosen apps. Only the connections go through the VPN.
- **No IPv6 for the chosen apps.** NordVPN's WireGuard servers are IPv4 only, so sing-box refuses IPv6 for the chosen apps and they fall back to IPv4. The rest of the Mac keeps IPv6.
- **Only processes inside the bundle match.** If an app hands work to a system service (for example, an app built on the system's WebKit loads pages through Apple's WebKit networking process), that traffic goes the normal way.
- **All of the Mac's non-private traffic passes through sing-box**, on its way out directly. If sing-box misbehaves, the whole Mac notices. `status` checks this.
- **A short network interruption** at install, uninstall and restart.
- **The NordVPN app pauses it; other full VPNs don't.** Connecting the NordVPN app pauses this automatically (see above). Another full VPN at the same time fights over the routes; `status` warns when the normal line exits in your VPN country. `install` refuses while the NordVPN app is connected.

## Troubleshooting

**`loopback connection to TUN range` in the log.** Harmless. sing-box notes a connection to its own TUN address and drops it.

**Every IPv4 TCP connection hangs, but ping, UDP and IPv6 work.** This is how I learned that the TUN address must lie outside the excluded ranges. An early version put the TUN device on `172.19.0.1/30` and excluded `172.16.0.0/12`. The TCP stack answers from the second address of the TUN subnet; that address was in an excluded range, so the answers left through the normal line, and every IPv4 TCP connection on the Mac sat in `SYN_SENT`. The script now uses `198.18.0.1/30` (a range reserved for benchmarking), and `status` checks IPv4 TCP every time. If you change the excluded ranges, keep the TUN address out of them.

**`status` says the chosen apps exit at home.** Is the job running (`status` says so)? Did you reopen the apps after the install? Is the app path in the settings the real one (the script resolves symlinks)?

**`status` warns that the normal line also exits in your VPN country.** Another VPN is connected. Disconnect it. (The NordVPN app itself shows as `Paused`, not as a problem.)

**`status` says `still on while the NordVPN app is connected`.** The switch job did not stop the VPN job. Check `msm-app-vpn doctor` and `/Library/Logs/msm-app-vpn/switch.log`; an install from before the pause existed needs `msm-app-vpn install` once.

**`STOP the key source did not return a WireGuard private key`.** Run your `key_command` by hand. It must print only the 44-character key.

**More detail from `test-link`:** `msm-app-vpn test-link --verbose` prints sing-box's own log lines.

## Files it creates

| Path | What | Owner, mode |
|---|---|---|
| `~/.config/msm-app-vpn/settings.json` | your settings (you write it) | you |
| `~/.config/msm-app-vpn/private-key` | the key, if you use `key_file` | you, 600 |
| `/Library/LaunchDaemons/msm.app-vpn.plist` | the background job | root, 644 |
| `/Library/LaunchDaemons/msm.app-vpn-switch.plist` | the switch job behind `on` and `off` | root, 644 |
| `/Library/Application Support/msm-app-vpn/bin/msm-app-vpn-switch` | the switch script that job runs | root, 755 |
| `/Library/Application Support/msm-app-vpn/switch/` | the switch folder; holds the file `off` while switched off | you, 755 |
| `/Library/Application Support/msm-app-vpn/bin/sing-box` | the copy of sing-box the job runs | root, 755 |
| `/Library/Application Support/msm-app-vpn/bin/msm-app-vpn-probe` | a second copy, used by `status` to test as a chosen app | root, 755 |
| `/Library/Application Support/msm-app-vpn/config.json` | the sing-box config, with the key | root, 600 |
| `/Library/Application Support/msm-app-vpn/installed.json` | apps, country, servers, hashes; no secrets | root, 644 |
| `/Library/Application Support/msm-app-vpn/state/` | sing-box's working folder | root |
| `/Library/Logs/msm-app-vpn/sing-box.log` | the log | root, 644 |
| `/Library/Logs/msm-app-vpn/switch.log` | one line per switch or pause | root, 644 |

`msm` in the names is the author's initials.

## Credits and licence

- [sing-box](https://github.com/SagerNet/sing-box) does the real work. It is GPL-3.0 and you install it separately with Homebrew; this repository contains none of its code.
- The idea of matching an app by its process path in sing-box came from [vpn-app-split](https://github.com/mubashirhussainkhadim/vpn-app-split), which routes one app through a system VPN that is already connected. I wrote this separately to use NordVPN's WireGuard directly, handle several apps, and keep the root job away from user-writable Homebrew paths.
- The NordVPN credentials endpoint is documented by the NordVPN user community.

MIT licence, see [LICENSE](LICENSE).
