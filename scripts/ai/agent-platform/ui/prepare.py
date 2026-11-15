#!/usr/bin/env python3
"""Apply our small overlay to the verified upstream source tree."""
import shutil
import sys
from pathlib import Path

source = Path(sys.argv[1]).resolve()
overlay = Path(sys.argv[2]).resolve()
main = source / 'backend/open_webui/main.py'
text = main.read_text()
anchor = "app.include_router(ollama.router, prefix='/ollama', tags=['ollama'])"
if text.count(anchor) != 1:
    raise SystemExit('Open WebUI main.py anchor changed')
text = text.replace(anchor, "from open_webui.routers import agent_platform\napp.include_router(agent_platform.router, prefix='/api/agent-platform-bridge', tags=['agent-platform'])\n\n" + anchor)
main.write_text(text)
shutil.copyfile(overlay / 'bridge.py', source / 'backend/open_webui/routers/agent_platform.py')
sidebar = source / 'src/lib/components/layout/Sidebar.svelte'
text = sidebar.read_text()
script_anchor = "\timport InboxButton from './InboxButton.svelte';"
nav_anchor = '\t\t\t\t\t<div id="pinned-menu-items-list">'
if text.count(script_anchor) != 1 or text.count(nav_anchor) != 1:
    raise SystemExit('Open WebUI sidebar anchors changed')
text = text.replace(script_anchor, "\timport AgentNav from './AgentNav.svelte';\n" + script_anchor)
text = text.replace(nav_anchor, '\t\t\t\t\t<AgentNav />\n\n' + nav_anchor)
sidebar.write_text(text)
shutil.copyfile(overlay / 'AgentNav.svelte', sidebar.parent / 'AgentNav.svelte')
route = source / 'src/routes/(app)/agent-platform'
route.mkdir(parents=True, exist_ok=False)
shutil.copyfile(overlay / 'AgentPage.svelte', route / '+page.svelte')
