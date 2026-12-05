"""Real local login/replay/DOM acceptance checks; isolated DB and mocked Figma/vision."""
import asyncio
from datetime import timedelta
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
import secrets
import sys
import tempfile
import threading
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import sessionmaker
from app.auth import issue_session
from app.business_automation.steps import compile_steps
from app.config import settings
from app.database import Base, engine, get_db, sync_engine
from app.models import BusinessAutomationCase, BusinessAutomationRun, DesignComparison, PlatformUser, PlatformRoleModuleVisibility
from app.routers import design_comparison as api
from app.routers import business_automation as automation_api
from app.services import design_automation as worker
from app.services import design_comparison_runner as dispatcher
from app.services.design_comparison import ComparisonError
from app.services.dom_comparison import merge_visual
from app.services.schedule_timing import shanghai_now
from app.workers import celery_app as jobs

ROOT = "/api/design-comparisons"
URL = "https://www.figma.com/design/Fixture/Test?node-id=12-34"
HTML = b'''<!doctype html><style>*{box-sizing:border-box}body{margin:0;background:white;font:14px/20px Arial}button{position:absolute;left:20px;top:30px;width:108px;height:40px;padding:0;border:0;border-radius:4px;background:#0000ff;color:white;font:14px/20px Arial}#hint{position:absolute;left:20px;top:90px;color:blue}#extra-label{position:absolute;left:20px;top:130px}</style><p>Logged in</p><button data-figma-id="20:1" onclick="document.querySelector('#hint').textContent='Saved'">Save</button><span id="hint" data-figma-id="20:2">Please confirm</span><span id="extra-label">Actual notice</span><svg width="10" height="10"><circle r="4" cx="5" cy="5"/></svg>'''


class Site(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, content, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        if self.path == "/login":
            self.reply(b'<form method="post" action="/auth"><label>Username<input name="user"></label><label>Password<input name="password" type="password"></label><button>Login</button></form>')
        elif self.path == "/app" and "fixture=session" in self.headers.get("Cookie", ""):
            self.reply(HTML)
        else:
            self.reply(b"Not authenticated", 403)

    def do_POST(self):
        content = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        assert b"fixture-user" in content and b"fixture-password" in content
        self.send_response(303)
        self.send_header("Set-Cookie", "fixture=session; HttpOnly; SameSite=Lax")
        self.send_header("Location", "/app")
        self.end_headers()


def figma(target):
    out = BytesIO()
    Image.new("RGB", (320, 240), "white").save(out, "PNG")
    return out.getvalue(), {"width": 320, "height": 240, "frame_width": 320, "frame_height": 240, "name": "Fixture " + target.node_id, "version": "test-version", "nodes": [
        {"id": target.node_id, "name": "Page", "type": "FRAME", "x": 0, "y": 0, "width": 320, "height": 240, "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}]},
        {"id": "20:1", "parent_id": target.node_id, "name": "Save button", "type": "FRAME", "x": 20, "y": 30, "width": 100, "height": 40, "cornerRadius": 4, "fills": [{"type": "SOLID", "color": {"r": 1, "g": 0, "b": 0}}]},
        {"id": "20:2", "parent_id": target.node_id, "name": "Hint", "type": "TEXT", "x": 20, "y": 90, "width": 90, "height": 20, "characters": "Saved successfully", "fontSize": 14, "fontWeight": 400, "fontFamily": "Arial", "lineHeightPx": 20, "fills": [{"type": "SOLID", "color": {"r": 1, "g": 0, "b": 0}}]},
        {"id": "20:4", "parent_id": target.node_id, "name": "Unmapped notice", "type": "TEXT", "x": 20, "y": 130, "width": 100, "height": 20, "characters": "Expected notice"},
        {"id": "20:5", "parent_id": target.node_id, "name": "Logo", "type": "VECTOR", "x": 200, "y": 10, "width": 10, "height": 10},
    ]}


def vision(*args, **kwargs):
    base = {"id": 1, "category": "asset", "severity": "low", "title": "Logo outline differs", "location": "Logo", "expected": "Design icon", "actual": "Actual icon", "suggestion": "Review SVG", "design_region": {"x": 62.5, "y": 4.16, "width": 3.125, "height": 4.16}, "actual_region": None}
    conflict = {**base, "id": 2, "node_id": "20:1", "metric": "width", "category": "size", "title": "Vision guess width", "design_region": {"x": 6.25, "y": 12.5, "width": 31.25, "height": 16.6667}}
    return {"summary": "Vision checked unmatched nodes and artwork", "issues": [base, conflict], "warnings": []}


async def main():
    from verify_design_workflow import main as verify
    await verify()


if __name__ == "__main__":
    asyncio.run(main())

