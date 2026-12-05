# Hardware target and observed environment

Observed 2026-12-03: Ubuntu 26.04.1 LTS, Linux 7.0.0-44-generic; AMD Ryzen 5 7535HS, 6 cores / 12 threads. `/proc/meminfo` reports 15,379,902,464 bytes RAM (about 14.3 GiB), 4 GiB swap; initial swap use zero. PCI 03:00.0 identifies Navi 24 [RX 6400/6500 XT/6500M], PCI 08:00.0 Rembrandt integrated graphics. Marketing identity RX 6550M is not inferred from PCI family name. Vulkan devices and usable VRAM require a run with GPU device nodes exposed.

Host sysfs exposes AMD DRM metadata, but this session has no `/dev/dri`; original rigel-inspect lists CPU only. CMake, Ninja, GCC, Bubblewrap, Podman, Python 3.14 and Vulkan SDK are installed. FFmpeg executable is absent. Bubblewrap exists but user namespace creation fails in this executor. Podman usability requires separate verification.

Resource admission must use discovered topology and live availability; never assume Vulkan1. Managed allocation ledgers are not total RSS or driver allocations. Reserve memory for host services and never silently replace a requested GPU profile with CPU inference.
