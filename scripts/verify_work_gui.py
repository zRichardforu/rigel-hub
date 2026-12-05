"""Deterministic GUI toolchain check, not an autonomous model acceptance test.

Run only after explicitly provisioning and selecting the GUI Work image.
No host display socket, external network or model is used.
"""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.config.schema import AppConfig
from backend.database.db import Database
from backend.work.store import WorkStore
from backend.work.container import PodmanWorkRuntime

SOURCE=r'''#include <X11/Xlib.h>
#include <unistd.h>
int main(){ Display* d=XOpenDisplay(nullptr); if(!d)return 2;
Window w=XCreateSimpleWindow(d,DefaultRootWindow(d),0,0,320,200,0,0,0xffffff);
XStoreName(d,w,"Rigel GUI toolchain check");XMapWindow(d,w);XSync(d,False);
usleep(100000);XDestroyWindow(d,w);XCloseDisplay(d);return 0; }
'''

async def main():
    with tempfile.TemporaryDirectory(prefix='rigel-gui-check-') as tmp:
        root=Path(tmp);cfg=AppConfig();cfg.work.container_image='localhost/rigel-work-gui:v1'
        store=WorkStore(Database(root/'db'),root);runtime=PodmanWorkRuntime(cfg,store);p=store.create_project('GUI toolchain verification')
        runtime.workspaces.write(p,'gui.cpp',SOURCE.encode())
        try:
            result=await runtime.run_command(p,'g++ gui.cpp -o gui $(pkg-config --cflags --libs x11) && test -x gui && xvfb-run -a ./gui',timeout_s=30)
            print(json.dumps({'test':'deterministic_gui_toolchain','result':result},indent=2))
            return 0 if result['ok'] else 1
        finally:await runtime.stop_all_containers()

if __name__=='__main__':raise SystemExit(asyncio.run(main()))
