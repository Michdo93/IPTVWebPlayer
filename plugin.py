#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IPTV Web Player Plugin für Enigma2/OpenATV
Stellt einen HLS-Webplayer auf Port 8766 bereit.
"""

from Plugins.Plugin import PluginDescriptor
from .server import IPTVServer

_server = None

def autostart(reason, **kwargs):
    global _server
    if reason == 0:  # Start
        # Verzögert starten damit Enigma2 vollständig hochgefahren ist
        import threading
        def delayed_start():
            import time, socket
            time.sleep(5)
            # Prüfen ob Port frei ist
            try:
                s = socket.socket()
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(('0.0.0.0', 8766))
                s.close()
            except OSError:
                import os
                os.system('fuser -k 8766/tcp')
                time.sleep(2)
            _server = IPTVServer()
            _server.start()
        threading.Thread(target=delayed_start, daemon=True).start()
    elif reason == 1:  # Stop
        if _server:
            _server.stop()

def Plugins(**kwargs):
    return [
        PluginDescriptor(
            name="IPTV Web Player",
            description="HLS-Webplayer für Enigma2-Streams im Browser",
            where=PluginDescriptor.WHERE_AUTOSTART,
            fnc=autostart,
        )
    ]
