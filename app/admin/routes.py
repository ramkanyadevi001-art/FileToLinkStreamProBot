from fastapi import APIRouter, Request, HTTPException, Depends
from fastapi.templating import Jinja2Templates
from app.database.connection import files_col, users_col, logs_col, settings
import re
import psutil

from app.security import require_admin
from app.streamer.transfers import registry

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])
templates = Jinja2Templates(directory="app/templates")

@router.get("/")
async def admin_dashboard(request: Request):
    total_users = await users_col.count_documents({})
    total_files = await files_col.count_documents({})
    
    # System Stats
    cpu_usage = psutil.cpu_percent()
    ram_usage = psutil.virtual_memory().percent
    
    return templates.TemplateResponse("admin/dashboard.html", {
        "request": request,
        "total_users": total_users,
        "total_files": total_files,
        "cpu": cpu_usage,
        "ram": ram_usage,
        "active": len(registry.active),
        "totals": registry.totals,
    })

@router.get("/users")
async def admin_users(request: Request):
    users = await users_col.find().to_list(100)
    return templates.TemplateResponse("admin/users.html", {"request": request, "users": users})

@router.get("/files")
async def admin_files(request: Request, q: str = None):
    query = {}
    if q:
        query = {"filename": {"$regex": re.escape(q[:100]), "$options": "i"}}
    
    files = await files_col.find(query).sort("created_at", -1).to_list(100)
    return templates.TemplateResponse("admin/files.html", {"request": request, "files": files, "query": q})

@router.post("/files/delete/{short_code}")
async def delete_file(request: Request, short_code: str):
    await files_col.delete_one({"short_code": short_code})
    return {"status": "success"}

@router.get("/stats")
async def admin_stats():
    """Live downloads/streams and this process's resource use."""
    process = psutil.Process()
    return {
        "totals": registry.totals,
        "active_transfers": [t.snapshot() for t in registry.active],
        "rss_mb": round(process.memory_info().rss / 1048576, 1),
        "cpu_seconds": round(sum(process.cpu_times()[:2]), 2),
        "open_connections": len(process.connections(kind="tcp")),
    }
