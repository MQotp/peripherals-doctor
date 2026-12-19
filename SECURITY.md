# Security

Peripherals Doctor runs some commands with administrator rights to restart devices. Please report anything that could let a device, a file or another program influence those commands privately via GitHub's "Report a vulnerability" (Security tab) rather than in a public issue.

What the app does to stay safe:
- It never builds privileged commands from device names (which any USB gadget can set). Only OS device IDs and a fixed list of service names reach a command, and they are quoted.
- On Windows the elevated script is passed in memory (`-EncodedCommand`), not as a file another program could swap. On Linux it only writes to `/sys/devices` and `/sys/bus`, after resolving symlinks.
- All privileged work for one repair runs in a single elevated step (one UAC / password prompt), and only for the devices the user asked to repair.
- Reports escape every string; exported reports leave out the computer's host name.
- Nothing is sent over the network. The camera is only used when the user clicks *Camera* and agrees, with a live preview, for 3 seconds; frames are never saved. On macOS the camera permission is handed back afterwards.
