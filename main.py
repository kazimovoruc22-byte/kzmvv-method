import os, json, subprocess, uuid, shutil
from fastapi import FastAPI, UploadFile, File, Form, Request
from fastapi.responses import JSONResponse, FileResponse
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

UPLOAD_FOLDER = "uploads"
OUTPUT_FOLDER = "outputs"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(OUTPUT_FOLDER, exist_ok=True)

def probe(path):
    r = subprocess.run(["ffprobe","-v","quiet","-print_format","json","-show_streams","-show_format",path],
                       capture_output=True, text=True)
    d = json.loads(r.stdout)
    v = next((s for s in d["streams"] if s["codec_type"]=="video"), None)
    return {
        "width": int(v.get("width",0)),
        "height": int(v.get("height",0)),
        "codec": v.get("codec_name",""),
        "primaries": v.get("color_primaries",""),
        "transfer": v.get("color_transfer",""),
        "space": v.get("color_space",""),
        "duration": float(v.get("duration",0) or d.get("format",{}).get("duration",0) or 0),
        "has_audio": any(s["codec_type"]=="audio" for s in d["streams"]),
    }

def is_hdr(info):
    # Əsl HDR: BT.2020 + PQ və ya HLG
    return info["primaries"]=="bt2020" and info["transfer"] in ["smpte2084","arib-std-b67"]

def build_cmd(inp, out, info, mode):
    hdr = is_hdr(info)
    is_4k = max(info["width"], info["height"]) >= 2160
    is_premium = mode in ("weekly","premium")

    # 4K + Premium/Həftəlik -> 4K saxla, yoxsa 1080p
    if is_4k and is_premium:
        tw, th = (2160, 3840) if info["height"] >= info["width"] else (3840, 2160)
        maxrate, buf = "45000k", "90000k"
    else:
        tw, th = (1080, 1920) if info["height"] >= info["width"] else (1920, 1080)
        maxrate, buf = "35000k", "70000k"

    base_audio = ["-c:a","aac","-b:a","192k","-ar","48000"] if info["has_audio"] else ["-an"]

    if hdr:
        # --- 1. HDR VARSA: toxunma, olduğu kimi saxla ---
        # Rəngə eq vurma, transfer-i dəyişmə
        vf = f"fps=60,scale={tw}:{th}:flags=lanczos,format=yuv420p10le"
        return [
            "ffmpeg","-y","-i",inp,
            "-vf",vf,
            "-c:v","libx265","-preset","medium","-profile:v","main10",
            "-crf","18","-maxrate",maxrate,"-bufsize",buf,
            "-pix_fmt","yuv420p10le",
            "-color_primaries",info["primaries"],
            "-color_trc",info["transfer"],
            "-colorspace",info["space"] or "bt2020nc",
            "-g","120","-keyint_min","120","-sc_threshold","0",
            "-r","60","-vsync","cfr",
            *base_audio,
            "-movflags","+faststart","-tag:v","hvc1",out
        ]
    else:
        # --- 2. HDR YOXDURSA: SDR -> HLG HDR əlavə elə ---
        # Bu, rtx fury kimi saytların elədiyidir: BT.709-u BT.2020 HLG-yə çevir
        # Yüngül eq - HDR parlaqlığı üçün, rəngi öldürmədən
        vf = (
            f"fps=60,scale={tw}:{th}:flags=lanczos,"
            f"eq=contrast=1.08:saturation=1.15:brightness=0.02:gamma=1.02,"
            f"format=yuv420p10le"
        )
        return [
            "ffmpeg","-y","-i",inp,
            "-vf",vf,
            "-c:v","libx265","-preset","medium","-profile:v","main10",
            "-crf","18","-maxrate",maxrate,"-bufsize",buf,
            "-pix_fmt","yuv420p10le",
            "-color_primaries","bt2020",
            "-color_trc","arib-std-b67", # HLG
            "-colorspace","bt2020nc",
            "-g","120","-keyint_min","120","-sc_threshold","0",
            "-r","60","-vsync","cfr",
            *base_audio,
            "-movflags","+faststart","-tag:v","hvc1",out
        ]

async def handle_optimize(request: Request):
    form = await request.form()
    up = None
    for k in ["file","video","upload","media"]:
        if k in form: up = form[k]; break
    if up is None:
        for v in form.values():
            if hasattr(v,"filename"): up = v; break
    if up is None:
        return JSONResponse({"error":"Fayl tapılmadı"}, status_code=400)

    mode = str(form.get("mode","standard")).lower()
    uid = str(uuid.uuid4())[:8]
    inp = os.path.join(UPLOAD_FOLDER, f"{uid}_{up.filename}")
    out = os.path.join(OUTPUT_FOLDER, f"{uid}_tiktok_ready.mp4")
    with open(inp,"wb") as f: shutil.copyfileobj(up.file, f)

    try:
        info = probe(inp)
        cmd = build_cmd(inp, out, info, mode)
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            return JSONResponse({"error": r.stderr[-2000:]}, status_code=500)
        # Frontend blob gözləyir, JSON yox - birbaşa faylı qaytarırıq
        return FileResponse(out, media_type="video/mp4", filename="kzmvv_tiktok_ready.mp4")
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)

@app.get("/")
def root(): return {"status":"ok"}

@app.post("/optimize")
async def optimize(request: Request): return await handle_optimize(request)

@app.post("/upload")
async def upload(request: Request): return await handle_optimize(request)

@app.get("/download/{filename}")
def download(filename: str):
    return FileResponse(os.path.join(OUTPUT_FOLDER, filename), media_type="video/mp4")
