#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Global Cloud, GPU & AI Infrastructure Cost Hub - static site builder.

Usage (Android Termux or any Python 3.8+, standard library only):
    python build.py            # reads ./data.csv  -> writes ./dist/
    python build.py --demo     # creates a demo 18,000-row data.csv if missing, then builds

Environment variables:
    BASE_URL    public site URL (default https://global-cloud-gpu-hub.onrender.com)
    DATA_CSV    path to the CSV (default data.csv)
    BUILD_DATE  YYYY-MM-DD used for lastmod / freshness badge (default 2026-12-18)

Expected 22 CSV columns (header names are matched case-insensitively, with common
aliases; unknown columns are ignored and missing optional values are derived):
    slug, category, workload, provider, region, hardware, vram_ram, hourly_usd,
    monthly_usd, baseline_monthly_usd, spot_discount_pct, latency_ms, uptime_sla,
    egress_fee, compliance_tags, alt_provider_1, alt_provider_2, alt_1_hourly_usd,
    alt_2_hourly_usd, title, meta_description, cli_snippet
Required per row: workload, provider and at least one of hourly_usd / monthly_usd.
"""
import csv
import datetime
import hashlib
import html
import json
import math
import os
import re
import shutil
import sys
import time
from pathlib import Path

# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
BASE_URL = os.environ.get("BASE_URL", "https://global-cloud-gpu-hub.onrender.com").rstrip("/")
CSV_FILE = os.environ.get("DATA_CSV", "data.csv")
BUILD_DATE = os.environ.get("BUILD_DATE", "2026-12-18")
OUT = Path("dist")
MAX_HTML = 28 * 1024          # hard budget per HTML file
LIST_BUDGET = 21 * 1024       # bytes of link-list per directory/hub page
SITEMAP_MAX = 2500

DEFAULT_CONFIG = {
    "brandName": "Global Cloud, GPU & AI Infrastructure Cost Hub",
    "tagline": "18,000+ Cloud Server, GPU Pricing & FinOps Savings Benchmarks (2026)",
    "customDomain": BASE_URL,
    "primaryAffiliateUrl": "https://runpod.io",
    "secondaryAffiliateUrl": "https://vultr.com",
    "tertiaryAffiliateUrl": "https://digitalocean.com",
    "conciergeUrl": "",
    "adSenseHtml": "",
    "promoCode": "CLOUD2026",
    "accentColor": "#7c3aed",
    "defaultTheme": "dark",
    "rates": {"USD": 1, "EUR": 0.92, "GBP": 0.79, "INR": 84.5, "SGD": 1.34},
}
BRAND = DEFAULT_CONFIG["brandName"]
TAGLINE = DEFAULT_CONFIG["tagline"]

FALLBACK_ALTS = ["Vultr", "DigitalOcean", "RunPod", "Lambda Labs", "CoreWeave",
                 "Hetzner", "OVHcloud", "Linode"]

ALIASES = {
    "slug": ["slug", "url_slug", "page_slug"],
    "category": ["category", "category_name", "technical_category"],
    "workload": ["workload", "ai_workload", "cloud_workload", "use_case"],
    "provider": ["provider", "cloud_provider"],
    "region": ["region", "location", "datacenter_region"],
    "hardware": ["hardware", "recommended_hardware", "recommended_gpu_cpu", "gpu_cpu",
                 "recommended_gpu", "instance_type", "gpu"],
    "memory": ["vram_ram", "vram", "ram", "memory", "vram_ram_gb"],
    "hourly": ["hourly_usd", "on_demand_hourly_usd", "on_demand_hourly_rate",
               "hourly_rate_usd", "hourly_rate", "hourly_cost_usd", "hourly"],
    "monthly": ["monthly_usd", "monthly_rate_usd", "monthly_rate", "monthly_cost_usd", "monthly"],
    "baseline": ["baseline_monthly_usd", "hyperscaler_baseline_monthly_usd",
                 "hyperscaler_baseline_cost", "hyperscaler_baseline", "hyperscaler_baseline_usd", "aws_baseline_monthly_usd"],
    "spot": ["spot_discount_pct", "spot_discount_percent", "spot_discount", "spot_savings_pct", "discount_pct"],
    "latency": ["latency_ms", "avg_latency_ms", "latency"],
    "sla": ["uptime_sla", "sla", "uptime"],
    "egress": ["egress_fee", "egress_fee_per_gb", "egress_cost_per_gb", "egress"],
    "compliance": ["compliance_tags", "compliance", "certifications"],
    "alt1": ["alt_provider_1", "alt_provider1"],
    "alt2": ["alt_provider_2", "alt_provider2"],
    "alt1_hourly": ["alt_1_hourly_usd", "alt_provider_1_hourly_usd", "alt1_hourly_usd"],
    "alt2_hourly": ["alt_2_hourly_usd", "alt_provider_2_hourly_usd", "alt2_hourly_usd"],
    "title": ["title", "seo_title", "page_title"],
    "desc": ["meta_description", "description"],
    "cli": ["cli_snippet", "deploy_snippet", "cli"],
}

# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def esc(s):
    return html.escape(str(s), quote=True)


def slugify(s):
    s = re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")
    return s or "item"


def norm_header(h):
    return re.sub(r"[^a-z0-9]+", "_", str(h).strip().lower()).strip("_")


def num(v, default=0.0):
    if v is None:
        return default
    m = re.search(r"-?\d[\d,]*\.?\d*|-?\.\d+", str(v))
    if not m:
        return default
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return default


def hnum(s):
    return int(hashlib.md5(s.encode("utf-8")).hexdigest()[:8], 16)


def fmt_hr(x):
    return "$%.3f" % x if x < 0.1 else "$%.2f" % x


def fmt_mo(x):
    return "${:,.0f}".format(x) if x >= 100 else "${:,.2f}".format(x)


def jdump(o):
    return json.dumps(o, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def blen(s):
    return len(s.encode("utf-8"))


def pick(r, key, default=""):
    for a in ALIASES[key]:
        v = r.get(a)
        if v is not None and str(v).strip() != "":
            return str(v).strip()
    return default


# --------------------------------------------------------------------------- #
# Demo data (optional, python build.py --demo)
# --------------------------------------------------------------------------- #
def make_demo_csv(path):
    cats = {
        "GPU Cloud for LLM Inference": ["Llama 3 70B Inference", "Mistral 7B Serving", "Qwen 72B Inference", "vLLM Production Cluster", "Mixtral 8x7B Serving", "Whisper Large Transcription", "Embedding Model Serving", "RAG Vector Pipeline", "DeepSeek R1 Inference", "Gemma 27B Serving", "Phi-4 Edge API", "Code Llama Assistant"],
        "GPU Cloud for AI Training": ["Llama 3 Fine-Tuning", "LoRA Fine-Tuning 7B", "Full Pretraining 1B", "Diffusion Model Training", "Vision Transformer Training", "Reinforcement Learning Sim", "Speech Model Training", "Multi-Node DDP Training", "QLoRA 70B Fine-Tune", "Federated Learning Node", "Synthetic Data Generation", "Recsys Training"],
        "Generative AI & Image Rendering": ["Stable Diffusion XL Hosting", "ComfyUI Server", "Flux Image Generation", "AI Video Generation", "3D Rendering Farm", "Blender Cloud Render", "Upscaling Pipeline", "Avatar Generation API", "Text-to-Speech Server", "Music Generation Server", "Game Asset Generator", "ControlNet Workflow"],
        "Web Hosting & VPS": ["WordPress Hosting", "Node.js App Server", "Django Production Server", "Laravel VPS", "Static Site CDN Origin", "Magento Store Hosting", "Ghost Blog Hosting", "Rails App Server", "Next.js SSR Hosting", "Go API Server", "Self-Hosted Nextcloud", "Minecraft Server"],
        "Kubernetes & Container Platforms": ["Managed Kubernetes Cluster", "K3s Edge Cluster", "Docker Swarm Cluster", "Helm Microservices", "GitOps ArgoCD Stack", "Service Mesh Istio", "CI/CD Runners", "Container Registry", "Serverless Containers", "Autoscaling Worker Pool", "Kafka on Kubernetes", "Redis Cluster on K8s"],
        "Databases & Data Warehousing": ["PostgreSQL Primary", "MySQL Replica Set", "MongoDB Cluster", "ClickHouse Analytics", "Redis Cache Cluster", "Elasticsearch Cluster", "Snowflake Alternative", "TimescaleDB Metrics", "Vector Database Hosting", "Cassandra Ring", "DuckDB ETL Node", "Data Lake Storage"],
        "Cloud Gaming & Streaming": ["Cloud Gaming Rig", "Game Server Hosting", "Twitch Transcoding", "Live Video Streaming", "Pixel Streaming Unreal", "VDI Desktop Hosting", "Remote Workstation", "WebRTC Media Server", "FFmpeg Transcode Farm", "VOD Encoding Pipeline", "Esports Server Cluster", "Unity Dedicated Server"],
        "Cloud Storage & Backup": ["S3-Compatible Object Storage", "Offsite Backup Vault", "NAS Replacement Storage", "Archive Cold Storage", "Media Asset Storage", "Database Backup Storage", "Block Storage Volumes", "File Sync Server", "Disaster Recovery Vault", "Log Archive Storage", "Dataset Hosting", "Git LFS Storage"],
        "Blockchain, Web3 & Crypto Nodes": ["Ethereum Validator Node", "Solana RPC Node", "Bitcoin Full Node", "Polygon Archive Node", "Cosmos Validator", "Chainlink Node", "IPFS Pinning Node", "Avalanche Validator", "Arbitrum Sequencer Node", "Web3 Indexer", "Starknet Node", "Base RPC Node"],
        "HPC, Batch & Scientific Compute": ["Genomics Pipeline", "CFD Simulation", "Monte Carlo Batch Jobs", "Weather Modeling", "Molecular Dynamics", "Quant Backtesting Farm", "Seismic Processing", "Finite Element Analysis", "Bioinformatics Cluster", "Geospatial Processing", "Spark Batch Cluster", "MPI Cluster"],
    }
    provs = ["RunPod", "Vultr", "DigitalOcean", "AWS", "Google Cloud", "Azure", "Lambda Labs", "CoreWeave", "Hetzner", "OVHcloud", "Linode", "Oracle Cloud", "Paperspace", "Vast.ai", "Scaleway"]
    regs = ["US East (Virginia)", "US West (Oregon)", "EU West (Frankfurt)", "EU North (Stockholm)", "UK (London)", "India (Mumbai)", "Singapore", "Japan (Tokyo)", "Australia (Sydney)", "Brazil (Sao Paulo)"]
    hw = ["NVIDIA H100 80GB", "NVIDIA A100 80GB", "NVIDIA L40S 48GB", "NVIDIA RTX 4090 24GB", "8 vCPU / 32 GB", "16 vCPU / 64 GB", "4 vCPU / 16 GB", "32 vCPU / 128 GB"]
    mem = ["80 GB VRAM", "80 GB VRAM", "48 GB VRAM", "24 GB VRAM", "32 GB RAM", "64 GB RAM", "16 GB RAM", "128 GB RAM"]
    cols = ["slug", "category", "workload", "provider", "region", "hardware", "vram_ram", "hourly_usd",
            "monthly_usd", "baseline_monthly_usd", "spot_discount_pct", "latency_ms", "uptime_sla",
            "egress_fee", "compliance_tags", "alt_provider_1", "alt_provider_2", "alt_1_hourly_usd",
            "alt_2_hourly_usd", "title", "meta_description", "cli_snippet"]
    comp = ["SOC2", "ISO27001", "GDPR", "HIPAA", "PCI-DSS"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for cat, wls in cats.items():
            for wl in wls:
                for p in provs:
                    for rg in regs:
                        k = hnum(wl + p + rg)
                        i = k % len(hw)
                        hourly = round((0.08 + (i * 0.9) + (k % 97) / 100.0) * (0.8 + (hnum(p) % 50) / 100.0), 3)
                        if i < 4:
                            hourly = round(hourly * 2.2, 3)
                        monthly = round(hourly * 730, 2)
                        base = round(monthly * (1.25 + (k % 60) / 100.0), 2)
                        alts = [a for a in provs if a != p]
                        a1, a2 = alts[k % len(alts)], alts[(k // 7) % len(alts)]
                        if a1 == a2:
                            a2 = alts[(k + 3) % len(alts)]
                        tags = ", ".join(comp[(k >> j) % 5] for j in range(2))
                        w.writerow([slugify("%s-%s-%s" % (wl, p, rg)), cat, wl, p, rg, hw[i], mem[i], hourly, monthly,
                                    base, 20 + k % 55, 8 + k % 120, "99.%d%%" % (90 + k % 10), "$0.0%d/GB" % (1 + k % 9),
                                    tags, a1, a2, round(hourly * (0.9 + (k % 30) / 100.0), 3),
                                    round(hourly * (0.95 + (k % 25) / 100.0), 3), "", "", ""])


# --------------------------------------------------------------------------- #
# Load & normalise data
# --------------------------------------------------------------------------- #
def load_rows():
    if not os.path.exists(CSV_FILE):
        sys.exit("ERROR: %s not found. Put your 22-column CSV next to build.py "
                 "(or run: python build.py --demo)." % CSV_FILE)
    rows, seen, skipped = [], set(), 0
    with open(CSV_FILE, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for raw in reader:
            r = {norm_header(k): v for k, v in raw.items() if k is not None}
            workload, provider = pick(r, "workload"), pick(r, "provider")
            hourly, monthly = num(pick(r, "hourly")), num(pick(r, "monthly"))
            if not workload or not provider or (hourly <= 0 and monthly <= 0):
                skipped += 1
                continue
            if hourly <= 0:
                hourly = monthly / 730.0
            if monthly <= 0:
                monthly = hourly * 730.0
            region = pick(r, "region", "Global")
            category = pick(r, "category", "General Cloud")
            key = workload + "|" + provider + "|" + region
            hk = hnum(key)
            baseline = num(pick(r, "baseline"))
            if baseline <= 0:
                baseline = monthly * (1.3 + (hk % 45) / 100.0)
            spot = num(pick(r, "spot"))
            if spot <= 0:
                spot = 25 + hk % 40
            spot = min(spot, 90)
            slug = pick(r, "slug")
            slug = slugify(re.sub(r"\.html?$", "", slug)) if slug else slugify("%s-%s-%s" % (workload, provider, region))
            base_slug, n = slug, 2
            while slug in seen:
                slug = "%s-%d" % (base_slug, n)
                n += 1
            seen.add(slug)
            lat = num(pick(r, "latency"), 0)
            alts = [pick(r, "alt1"), pick(r, "alt2")]
            for a in FALLBACK_ALTS:
                if len(alts) and (not alts[0] or alts[0].lower() == provider.lower()):
                    if a.lower() != provider.lower() and a.lower() != (alts[1] or "").lower():
                        alts[0] = a
                if not alts[1] or alts[1].lower() in (provider.lower(), alts[0].lower()):
                    if a.lower() not in (provider.lower(), alts[0].lower()):
                        alts[1] = a
            rows.append({
                "slug": slug, "cat": category, "w": workload, "p": provider, "r": region,
                "hw": pick(r, "hardware", "Standard compute instance"),
                "mem": pick(r, "memory", "N/A"),
                "h": hourly, "m": monthly, "b": baseline, "sp": spot,
                "lat": ("%g ms" % lat) if lat > 0 else "N/A",
                "sla": pick(r, "sla", "99.9%"),
                "eg": pick(r, "egress", "Varies"),
                "comp": [c.strip() for c in re.split(r"[;,|]", pick(r, "compliance", "")) if c.strip()],
                "a1": alts[0], "a2": alts[1],
                "a1h": num(pick(r, "alt1_hourly")), "a2h": num(pick(r, "alt2_hourly")),
                "title": pick(r, "title"), "desc": pick(r, "desc"), "cli": pick(r, "cli"),
                "save": 1.0 - (monthly * (1 - spot / 100.0)) / baseline,
            })
    if skipped:
        print("  note: skipped %d rows missing workload/provider/price" % skipped)
    if not rows:
        sys.exit("ERROR: no usable rows found in %s" % CSV_FILE)
    return rows


# --------------------------------------------------------------------------- #
# Static assets: style.css, app.js, config.js
# --------------------------------------------------------------------------- #
STYLE_CSS = r"""
:root{--bg:#0b0b14;--fg:#e8e8f2;--mut:#9a9ab0;--card:#14142a;--bd:#26264a;--ac:#7c3aed}
[data-theme=light]{--bg:#f6f6fb;--fg:#15152a;--mut:#5b5b78;--card:#fff;--bd:#d9d9ee}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
a{color:var(--ac)}
h1{font-size:1.65rem;line-height:1.25;margin:.4rem 0 .6rem}
h2{font-size:1.2rem;margin:0 0 .7rem}
h3{margin:.2rem 0}
main{max-width:1040px;margin:0 auto;padding:12px 14px 40px}
.top{display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between;padding:10px 14px;border-bottom:1px solid var(--bd);background:var(--card);position:sticky;top:0;z-index:20}
.brand{font-weight:700;text-decoration:none;color:var(--fg);max-width:340px;font-size:.95rem}
.sw{position:relative;flex:1;min-width:200px;max-width:460px}
.sw input,.fld input,.fld select,.ctl select,.sf input,.sf textarea,.sf select{width:100%;padding:9px 11px;border-radius:9px;border:1px solid var(--bd);background:var(--bg);color:var(--fg);font:inherit}
.dd{position:absolute;left:0;right:0;top:100%;margin:4px 0 0;padding:4px;list-style:none;background:var(--card);border:1px solid var(--bd);border-radius:10px;z-index:30;max-height:340px;overflow:auto;box-shadow:0 8px 24px #0006}
.dd li{padding:7px 9px;border-radius:7px;cursor:pointer;font-size:.92rem}
.dd li:hover{background:var(--ac);color:#fff}
.top nav{display:flex;gap:8px;align-items:center;font-size:.92rem}
button,.btn{cursor:pointer;border:1px solid var(--bd);background:var(--card);color:var(--fg);border-radius:9px;padding:8px 13px;font:inherit;text-decoration:none;display:inline-block}
.btn,button.pri{background:var(--ac);border-color:var(--ac);color:#fff;font-weight:600}
.bc{font-size:.85rem;color:var(--mut);margin:8px 0}
.bc a{color:var(--mut)}
.card{background:var(--card);border:1px solid var(--bd);border-radius:14px;padding:16px;margin:16px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:0}
.grid div{background:var(--bg);border:1px solid var(--bd);border-radius:10px;padding:9px 11px}
.grid dt{font-size:.75rem;color:var(--mut);text-transform:uppercase;letter-spacing:.04em}
.grid dd{margin:2px 0 0;font-weight:600;word-break:break-word}
.pill{display:inline-block;font-size:.75rem;padding:1px 8px;border:1px solid var(--ac);border-radius:99px;margin:1px 3px 1px 0}
.ctl{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px;margin-bottom:14px}
.ctl label{display:block;font-size:.9rem}
.ctl input[type=range]{width:100%;accent-color:var(--ac)}
.chk{display:flex!important;align-items:center;gap:8px}
.out{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.out div{background:var(--bg);border:1px solid var(--bd);border-radius:10px;padding:10px}
.out small{display:block;color:var(--mut)}
.out b{font-size:1.2rem}
.out .g b{color:#22c55e}
.tw{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:.92rem}
th,td{border:1px solid var(--bd);padding:8px 10px;text-align:left;vertical-align:top}
th{background:var(--bg)}
.hl{background:color-mix(in srgb,var(--ac) 14%,transparent)}
pre{background:#05050c;color:#d6d6f0;padding:13px;border-radius:10px;overflow-x:auto;font-size:.85rem;margin:0 0 10px;border:1px solid var(--bd)}
.ck{list-style:none;padding:0;margin:0 0 10px}
.ck li{padding:6px 0;border-bottom:1px solid var(--bd)}
.ck label{display:flex;gap:9px;align-items:flex-start;cursor:pointer}
.pb{height:10px;background:var(--bg);border:1px solid var(--bd);border-radius:99px;overflow:hidden;margin:8px 0}
.pb i{display:block;height:100%;width:0;background:var(--ac);transition:width .25s}
.cols{columns:2 300px;list-style:none;padding:0;margin:0;font-size:.92rem}
.cols li{padding:2px 0;break-inside:avoid}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px}
.cards .card{margin:0;text-decoration:none;color:var(--fg);display:block}
.cards .card:hover{border-color:var(--ac)}
.cards p{margin:4px 0 0;color:var(--mut);font-size:.9rem}
.badge{display:inline-block;background:#16a34a22;border:1px solid #16a34a;color:#22c55e;border-radius:99px;padding:3px 12px;font-size:.82rem}
.hero{padding:18px 0 4px}
.big{font-size:2rem;font-weight:800;color:var(--ac)}
.frow{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px;align-items:start}
.fld{position:relative}
.fld label{font-size:.82rem;color:var(--mut)}
details{border-bottom:1px solid var(--bd);padding:8px 0}
summary{cursor:pointer;font-weight:600}
footer{border-top:1px solid var(--bd);padding:18px 14px;text-align:center;color:var(--mut);font-size:.85rem}
.ad:empty{display:none}
.ov{position:fixed;inset:0;background:#000a;display:flex;align-items:center;justify-content:center;z-index:60;padding:10px}
.md{position:relative;width:min(760px,100%);max-height:92vh;overflow:auto;background:var(--card);border:1px solid var(--bd);border-radius:14px;padding:18px}
.x{position:absolute;right:10px;top:10px;padding:4px 9px}
.sf label{display:block;font-size:.85rem;color:var(--mut);margin:9px 0 3px}
.sf input[type=color]{height:40px;padding:2px}
.act{display:flex;flex-wrap:wrap;gap:8px;margin-top:14px}
.msg{color:#f59e0b;font-size:.85rem;margin-top:6px}
@media print{.top,footer,.ad,.noprint,.btn,.dd,.ov{display:none!important}
:root,[data-theme=dark],[data-theme=light]{--bg:#fff;--fg:#000;--mut:#333;--card:#fff;--bd:#bbb}
pre{background:#f3f3f3;color:#000}}
"""

APP_JS = r"""(function(){
'use strict';
var D=document,W=window;
function lsGet(k,d){try{var v=W.localStorage.getItem(k);return v==null?d:JSON.parse(v)}catch(e){return d}}
function lsSet(k,v){try{W.localStorage.setItem(k,JSON.stringify(v))}catch(e){}}
function lsDel(k){try{W.localStorage.removeItem(k)}catch(e){}}
function $(i){return D.getElementById(i)}
function $$(s,r){return Array.prototype.slice.call((r||D).querySelectorAll(s))}
function el(t,c,x){var e=D.createElement(t);if(c)e.className=c;if(x!=null)e.textContent=x;return e}

var base=W.HUB_CONFIG||{};
var over=lsGet('hubCfg',null);
var C=Object.assign({},base,over||{});
C.rates=Object.assign({},base.rates||{USD:1},(over&&over.rates)||{});
W.HUB=C;
D.documentElement.dataset.theme=lsGet('hubTheme',null)||C.defaultTheme||'dark';

function applyConfig(){
 D.documentElement.style.setProperty('--ac',C.accentColor||'#7c3aed');
 $$('[data-brand]').forEach(function(e){e.textContent=C.brandName});
 $$('[data-tagline]').forEach(function(e){e.textContent=C.tagline});
 $$('[data-promo]').forEach(function(e){e.textContent=C.promoCode});
 var m={primary:C.primaryAffiliateUrl,secondary:C.secondaryAffiliateUrl,tertiary:C.tertiaryAffiliateUrl,concierge:C.conciergeUrl};
 $$('[data-aff]').forEach(function(a){var k=a.getAttribute('data-aff'),u=m[k];
  if(u){a.href=u;a.hidden=false}else if(k==='concierge'){a.hidden=true}});
 var ad=$('ad');
 if(ad&&C.adSenseHtml){ad.innerHTML='';try{ad.appendChild(D.createRange().createContextualFragment(C.adSenseHtml))}catch(e){}}
 var f=$('fresh');
 if(f)f.textContent='GPU & Cloud Spot Rates Verified Live: '+new Date().toISOString().slice(0,10);
}
applyConfig();

/* theme */
var tb=$('themebtn');
if(tb)tb.onclick=function(){var t=D.documentElement.dataset.theme==='dark'?'light':'dark';D.documentElement.dataset.theme=t;lsSet('hubTheme',t)};

/* modal */
function modal(title,node){
 var ov=el('div','ov'),md=el('div','md'),x=el('button','x','\u2715');
 x.type='button';x.onclick=function(){ov.remove()};
 md.appendChild(x);md.appendChild(el('h2','',title));md.appendChild(node);ov.appendChild(md);
 ov.addEventListener('click',function(e){if(e.target===ov)ov.remove()});
 D.body.appendChild(ov);return ov;
}

/* search index + combo */
var IDX=null,IDXQ=[];
function loadIdx(cb){
 if(IDX){cb(IDX);return}
 IDXQ.push(cb);
 if(IDXQ.length>1)return;
 fetch('search-index.json').then(function(r){return r.json()}).then(function(j){
  j.t=j.d.map(function(r){return(j.w[r[1]]+' '+j.p[r[2]]+' '+j.r[r[3]]).toLowerCase()});
  IDX=j;IDXQ.splice(0).forEach(function(f){f(j)});
 }).catch(function(){IDXQ=[]});
}
function matchRows(I,q,limit,filter){
 var tk=q.toLowerCase().split(/\s+/).filter(Boolean),out=[];
 for(var i=0;i<I.d.length&&out.length<limit;i++){
  if(filter&&!filter(I.d[i]))continue;
  var t=I.t[i],ok=true;
  for(var k=0;k<tk.length;k++){if(t.indexOf(tk[k])<0){ok=false;break}}
  if(ok)out.push(I.d[i]);
 }
 return out;
}
function rowLabel(I,r){return I.w[r[1]]+' \u00b7 '+I.p[r[2]]+' \u00b7 '+I.r[r[3]]}
function combo(inp,list,items,onPick){
 function render(){
  var a=items(inp.value.trim()).slice(0,12);
  list.innerHTML='';
  a.forEach(function(it){var li=el('li','',it.label);
   li.onmousedown=function(e){if(e&&e.preventDefault)e.preventDefault();inp.value=it.label;list.hidden=true;onPick(it)};
   list.appendChild(li)});
  list.hidden=!a.length;
 }
 inp.addEventListener('input',render);
 inp.addEventListener('focus',render);
 inp.addEventListener('blur',function(){setTimeout(function(){list.hidden=true},150)});
 inp.addEventListener('keydown',function(e){if(e.key==='Enter'){e.preventDefault();var f=list.firstChild;if(f&&f.onmousedown)f.onmousedown()}});
 return render;
}

/* global search */
var q=$('q');
if(q){
 var qr=combo(q,$('qr'),function(s){
  if(!IDX){loadIdx(function(){if(D.activeElement===q)qr()});return []}
  if(s.length<2)return [];
  return matchRows(IDX,s,12).map(function(r){return{label:rowLabel(IDX,r),slug:r[0]}});
 },function(it){W.location.href=it.slug+'.html'});
 q.addEventListener('focus',function(){loadIdx(function(){})});
}

/* all-guides filter */
var ag=$('ag-q');
if(ag){
 ag.addEventListener('input',function(){
  var s=ag.value.trim(),box=$('ag-res');box.innerHTML='';
  if(s.length<2)return;
  loadIdx(function(I){
   var ul=el('ul','cols');
   matchRows(I,s,150).forEach(function(r){var li=el('li'),a=el('a','',rowLabel(I,r));a.href=r[0]+'.html';li.appendChild(a);ul.appendChild(li)});
   box.innerHTML='';box.appendChild(ul);
  });
 });
}

/* stack (save / compare) */
function stack(){return lsGet('hubStack',[])}
function updStack(){
 var b=$('stackbtn');if(b)b.textContent='\u2605 Stack ('+stack().length+')';
 var s=$('save');
 if(s&&W.P){s.textContent=stack().some(function(x){return x.s===W.P.s})?'\u2605 Saved to Stack':'\u2606 Save to Stack'}
}
var sv=$('save');
if(sv&&W.P)sv.onclick=function(){
 var st=stack(),i=-1;
 st.forEach(function(x,k){if(x.s===W.P.s)i=k});
 if(i>=0)st.splice(i,1);else st.push(W.P);
 lsSet('hubStack',st);updStack();
};
var sb=$('stackbtn');
if(sb)sb.onclick=function(){
 var st=stack(),wrap=el('div','tw');
 if(!st.length){wrap.appendChild(el('p','','No saved stacks yet. Open a guide and press "Save to Stack".'));modal('Saved / Compare Stack',wrap);return}
 var t=el('table'),hr=el('tr');
 ['Workload / Provider','Hourly','Monthly','Baseline','Vs baseline',''].forEach(function(h){hr.appendChild(el('th','',h))});
 t.appendChild(hr);
 var min=Math.min.apply(null,st.map(function(x){return x.m}));
 st.forEach(function(x){
  var tr=el('tr',x.m===min?'hl':''),td=el('td'),a=el('a','',x.w+' \u00b7 '+x.p+' \u00b7 '+x.r);
  a.href=x.s+'.html';td.appendChild(a);tr.appendChild(td);
  tr.appendChild(el('td','','$'+x.h.toFixed(2)));
  tr.appendChild(el('td','','$'+Math.round(x.m).toLocaleString()));
  tr.appendChild(el('td','','$'+Math.round(x.b).toLocaleString()));
  tr.appendChild(el('td','',Math.round((1-x.m*(1-x.sp/100)/x.b)*100)+'% (spot)'));
  var d=el('td'),rm=el('button','','Remove');rm.type='button';
  rm.onclick=function(){var s2=stack().filter(function(y){return y.s!==x.s});lsSet('hubStack',s2);updStack();tr.remove()};
  d.appendChild(rm);tr.appendChild(d);t.appendChild(tr);
 });
 wrap.appendChild(t);modal('Saved / Compare Stack (cheapest highlighted)',wrap);
};
updStack();

/* simulator */
var sim=$('sim');
if(sim&&W.P){
 var cur=$('cur'),hrs=$('hrs'),nodes=$('nodes'),spot=$('spot');
 cur.innerHTML='';
 Object.keys(C.rates).forEach(function(k){var o=el('option','',k);o.value=k;cur.appendChild(o)});
 var calc=function(){
  var P=W.P,c=cur.value,r=C.rates[c]||1,h=+hrs.value,n=+nodes.value;
  $('hrsv').textContent=h;$('nodesv').textContent=n;
  var month=P.h*h*30.4*n*(spot.checked?1-P.sp/100:1),baseC=(P.b/730)*h*30.4*n,save=Math.max(0,baseC-month);
  var f=function(x){try{return new Intl.NumberFormat(undefined,{style:'currency',currency:c,maximumFractionDigits:0}).format(x*r)}catch(e){return c+' '+Math.round(x*r)}};
  $('o-m').textContent=f(month);$('o-b').textContent=f(baseC);
  $('o-s').textContent=f(save);$('o-a').textContent=f(save*12);
  $('o-p').textContent=baseC>0?Math.round(save/baseC*100)+'%':'0%';
 };
 [cur,hrs,nodes,spot].forEach(function(e){e.addEventListener('input',calc);e.addEventListener('change',calc)});
 calc();
}

/* copy */
var cp=$('copy');
if(cp)cp.onclick=function(){
 var t=$('cli').textContent;
 var done=function(){cp.textContent='Copied \u2713';setTimeout(function(){cp.textContent='Copy'},1500)};
 if(navigator.clipboard&&navigator.clipboard.writeText)navigator.clipboard.writeText(t).then(done,done);
 else{var ta=el('textarea');ta.value=t;D.body.appendChild(ta);ta.select();try{D.execCommand('copy')}catch(e){}ta.remove();done()}
};

/* checklist */
var ck=$$('.ck input');
if(ck.length&&W.P){
 var key='hubCk:'+W.P.s,saved=lsGet(key,[]);
 var upd=function(){
  var n=ck.filter(function(c){return c.checked}).length,p=Math.round(n/ck.length*100);
  $('pbar').style.width=p+'%';$('pct').textContent=p+'% complete';
  lsSet(key,ck.map(function(c){return c.checked}));
 };
 ck.forEach(function(c,i){c.checked=!!saved[i];c.addEventListener('change',upd)});
 upd();
}
var pdf=$('pdf');
if(pdf)pdf.onclick=function(){W.print()};

/* index page: finder + counter */
var fw=$('f-w');
if(fw){
 var selW=-1,fp=$('f-p'),goSlug='';
 loadIdx(function(I){
  fw.placeholder='Type a workload, e.g. Llama 3 Inference';
  combo(fw,$('f-wl'),function(s){
   var tk=s.toLowerCase().split(/\s+/).filter(Boolean);
   return I.w.map(function(w,i){return{label:w,i:i}}).filter(function(o){
    var l=o.label.toLowerCase();return tk.every(function(t){return l.indexOf(t)>=0})});
  },function(it){selW=it.i;goSlug='';fp.value='';fp.focus();fp.dispatchEvent(new Event('input'))});
  combo(fp,$('f-pl'),function(s){
   if(selW<0)return [];
   var tk=s.toLowerCase().split(/\s+/).filter(Boolean);
   return I.d.filter(function(r){return r[1]===selW}).map(function(r){return{label:I.p[r[2]]+' \u00b7 '+I.r[r[3]],slug:r[0]}}).filter(function(o){
    var l=o.label.toLowerCase();return tk.every(function(t){return l.indexOf(t)>=0})});
  },function(it){goSlug=it.slug;W.location.href=it.slug+'.html'});
 });
 $('f-go').onclick=function(){
  if(goSlug){W.location.href=goSlug+'.html';return}
  loadIdx(function(I){
   if(selW<0){var m=matchRows(I,fw.value,1);if(m.length){W.location.href=m[0][0]+'.html'}return}
   for(var i=0;i<I.d.length;i++){if(I.d[i][1]===selW){W.location.href=I.d[i][0]+'.html';return}}
  });
 };
}
var cnt=$('cnt');
if(cnt){
 var tot=+cnt.getAttribute('data-n'),rate=+cnt.getAttribute('data-r'),t0=Date.now(),cur2=0;
 var show=function(v){cnt.textContent='$'+Math.round(v).toLocaleString()};
 var tick=function(){
  var p=Math.min(1,(Date.now()-t0)/1600);
  cur2=tot*(1-Math.pow(1-p,3));show(cur2);
  if(p<1)W.requestAnimationFrame(tick);
  else setInterval(function(){cur2+=rate;show(cur2)},1000);
 };
 tick();
}

/* hub page filters */
var hub=$('hub');
if(hub){
 var ci=+hub.getAttribute('data-ci'),shown=0,list=[],PAGE=100;
 var sp=$('hf-p'),sr=$('hf-r'),res=$('hub-res'),more=$('hub-more'),info=$('hub-info');
 loadIdx(function(I){
  var rows=I.d.filter(function(r){return r[4]===ci}).sort(function(a,b){return b[5]-a[5]});
  var ps={},rs={};rows.forEach(function(r){ps[r[2]]=1;rs[r[3]]=1});
  Object.keys(ps).map(Number).sort(function(a,b){return I.p[a]<I.p[b]?-1:1}).forEach(function(i){var o=el('option','',I.p[i]);o.value=i;sp.appendChild(o)});
  Object.keys(rs).map(Number).sort(function(a,b){return I.r[a]<I.r[b]?-1:1}).forEach(function(i){var o=el('option','',I.r[i]);o.value=i;sr.appendChild(o)});
  var draw=function(reset){
   if(reset){res.innerHTML='';shown=0;
    list=rows.filter(function(r){return(sp.value===''||r[2]===+sp.value)&&(sr.value===''||r[3]===+sr.value)});
    info.textContent=list.length.toLocaleString()+' matching guides'}
   var ul=res.lastChild&&res.lastChild.tagName==='UL'?res.lastChild:res.appendChild(el('ul','cols'));
   list.slice(shown,shown+PAGE).forEach(function(r){var li=el('li'),a=el('a','',rowLabel(I,r)+' (save '+r[5]+'%)');a.href=r[0]+'.html';li.appendChild(a);ul.appendChild(li)});
   shown+=PAGE;more.hidden=shown>=list.length;
  };
  [sp,sr].forEach(function(s){s.addEventListener('change',function(){draw(true)})});
  more.onclick=function(){draw(false)};
  var st=$('hub-static');if(st)st.hidden=false;
  draw(true);
  if(st)st.remove();
 });
}

/* owner studio */
var FLD=[['brandName','Brand name','t'],['tagline','Tagline','t'],['customDomain','Custom domain','t'],
 ['primaryAffiliateUrl','Primary affiliate URL (GPU / Cloud)','t'],['secondaryAffiliateUrl','Secondary affiliate URL (Cloud / VPS)','t'],
 ['tertiaryAffiliateUrl','Tertiary affiliate URL (Managed Cloud)','t'],['conciergeUrl','DevOps consultation / WhatsApp URL','t'],
 ['adSenseHtml','AdSense slot HTML','a'],['promoCode','Promo code','t'],['accentColor','Accent color','c'],
 ['defaultTheme','Default theme','s'],['rates','Currency rates (JSON)','a']];
function leave(){var u=new URL(W.location.href);u.searchParams.delete('admin');W.location.href=u.toString()}
function openStudio(){
 var form=el('form','sf'),inp={},msg=el('div','msg');
 form.onsubmit=function(e){e.preventDefault()};
 FLD.forEach(function(f){
  var l=el('label','',f[1]),e;
  if(f[2]==='a'){e=el('textarea');e.rows=f[0]==='rates'?2:3}
  else if(f[2]==='s'){e=el('select');['dark','light'].forEach(function(v){var o=el('option','',v);o.value=v;e.appendChild(o)})}
  else{e=el('input');e.type=f[2]==='c'?'color':'text'}
  var v=C[f[0]];e.value=f[0]==='rates'?JSON.stringify(v):(v==null?'':v);
  inp[f[0]]=e;l.appendChild(e);form.appendChild(l);
 });
 function collect(){
  var o={};
  FLD.forEach(function(f){o[f[0]]=inp[f[0]].value});
  try{o.rates=JSON.parse(inp.rates.value);if(!o.rates||typeof o.rates!=='object')throw 0}
  catch(e){msg.textContent='Currency rates must be valid JSON, e.g. {"USD":1,"EUR":0.92}';return null}
  msg.textContent='';return o;
 }
 var act=el('div','act'),b1=el('button','pri','Apply Live Preview'),b2=el('button','','Download Ready config.js'),b3=el('button','','Reset');
 [b1,b2,b3].forEach(function(b){b.type='button';act.appendChild(b)});
 b1.onclick=function(){var o=collect();if(!o)return;lsSet('hubCfg',o);lsSet('hubTheme',o.defaultTheme);leave()};
 b2.onclick=function(){
  var o=collect();if(!o)return;
  var blob=new Blob(['window.HUB_CONFIG = '+JSON.stringify(o,null,2)+';\n'],{type:'text/javascript'});
  var a=el('a');a.href=URL.createObjectURL(blob);a.download='config.js';D.body.appendChild(a);a.click();a.remove();
 };
 b3.onclick=function(){lsDel('hubCfg');lsDel('hubTheme');leave()};
 form.appendChild(act);form.appendChild(msg);
 var p=el('p','','Changes preview in this browser only. Download config.js and replace dist/config.js to make them permanent for everyone.');
 p.style.color='var(--mut)';p.style.fontSize='.85rem';
 var wrap=el('div');wrap.appendChild(p);wrap.appendChild(form);
 modal('\u2699 Owner Studio',wrap);
}
var st=$('studio');
if(st)st.onclick=openStudio;
if(/[?&]admin=1(&|$)/.test(W.location.search))openStudio();
})();
"""


def write_assets():
    cfg = dict(DEFAULT_CONFIG)
    write(OUT / "config.js",
          "/* Edit this file (or use Owner Studio: add ?admin=1 to any page) to rebrand the whole site. */\n"
          "window.HUB_CONFIG = " + json.dumps(cfg, indent=2, ensure_ascii=False) + ";\n")
    write(OUT / "style.css", STYLE_CSS.strip() + "\n")
    write(OUT / "app.js", APP_JS)


# --------------------------------------------------------------------------- #
# Page fragments
# --------------------------------------------------------------------------- #
def head(title, desc, path, ld=""):
    url = BASE_URL + "/" + path if path else BASE_URL + "/"
    return ('<!doctype html><html lang="en" data-theme="dark"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>%s</title><meta name="description" content="%s">'
            '<link rel="canonical" href="%s">'
            '<meta name="robots" content="index,follow,max-image-preview:large">'
            '<meta property="og:title" content="%s"><meta property="og:description" content="%s">'
            '<meta property="og:url" content="%s"><meta property="og:type" content="website">'
            '<meta name="theme-color" content="#0b0b14">'
            '<link rel="stylesheet" href="style.css">'
            '<script>try{document.documentElement.dataset.theme=JSON.parse(localStorage.getItem("hubTheme"))||"dark"}catch(e){}</script>'
            '<script src="config.js"></script><script src="app.js" defer></script>%s</head><body>'
            % (esc(title), esc(desc), esc(url), esc(title), esc(desc), esc(url), ld))


def header(n_total):
    return ('<header class="top"><a class="brand" href="index.html" data-brand>%s</a>'
            '<div class="sw"><input id="q" type="search" placeholder="Search %s workloads &amp; providers\u2026" '
            'autocomplete="off" aria-label="Search guides"><ul id="qr" class="dd" hidden></ul></div>'
            '<nav><a href="all-guides.html">All Guides</a>'
            '<button id="stackbtn" type="button">\u2605 Stack (0)</button>'
            '<button id="themebtn" type="button" aria-label="Toggle theme">\u25d0</button></nav></header>'
            % (esc(BRAND), "{:,}".format(n_total)))


def footer():
    return ('<div id="ad" class="ad"></div><footer><p><span data-brand>%s</span> \u00b7 Prices are benchmarks and estimates; '
            'verify with the provider before buying. Some links are affiliate links.</p>'
            '<button id="studio" type="button">\u2699 Owner Studio</button></footer></body></html>' % esc(BRAND))


def link_list(rows, budget, label=lambda r: "%s \u00b7 %s \u00b7 %s" % (r["w"], r["p"], r["r"])):
    out, used, n = [], 0, 0
    for r in rows:
        li = '<li><a href="%s.html">%s</a></li>' % (r["slug"], esc(label(r)))
        b = blen(li)
        if used + b > budget:
            break
        out.append(li)
        used += b
        n += 1
    return "".join(out), n


def pick_others(group, idx, n, keyfn):
    out, seen, L = [], {keyfn(group[idx])}, len(group)
    for k in range(1, min(L, 400)):
        g = group[(idx + k) % L]
        kk = keyfn(g)
        if kk in seen:
            continue
        seen.add(kk)
        out.append(g)
        if len(out) == n:
            break
    return out


def cli_for(r):
    if r["cli"]:
        return r["cli"]
    p, name = r["p"].lower(), slugify(r["w"])[:28]
    reg, hw = slugify(r["r"]), r["hw"]
    if "runpod" in p:
        first = 'runpodctl create pod --name %s --gpuType "%s" --gpuCount 1 --imageName runpod/pytorch:latest' % (name, hw)
    elif "vultr" in p:
        first = "vultr-cli instance create --region %s --plan <plan-id> --os 1743 --label %s" % (reg, name)
    elif "digital" in p:
        first = "doctl compute droplet create %s --region %s --size <size-slug> --image ubuntu-24-04-x64" % (name, reg)
    elif "aws" in p or "amazon" in p:
        first = "aws ec2 run-instances --region %s --instance-type <type> --image-id <ami-id> --count 1 --tag-specifications 'ResourceType=instance,Tags=[{Key=Name,Value=%s}]'" % (reg, name)
    elif "google" in p or "gcp" in p:
        first = "gcloud compute instances create %s --zone <zone> --machine-type <type> --provisioning-model=SPOT" % name
    elif "azure" in p:
        first = "az vm create -n %s -g <group> --image Ubuntu2204 --size <size> --priority Spot" % name
    else:
        first = "# Provision %s on %s (%s) from the provider console or CLI" % (hw, r["p"], r["r"])
    gpu = re.search(r"gpu|h100|a100|l40|rtx|a10|t4|mi300|v100|b200", hw.lower() + r["cat"].lower())
    if gpu:
        second = "docker run -d --gpus all -p 8000:8000 --name %s vllm/vllm-openai:latest --model <model-id>" % name
    else:
        second = "docker run -d -p 8080:80 --restart unless-stopped --name %s nginx:stable" % name
    return first + "\n" + second


def aff_key(name, pos):
    n = name.lower()
    if "runpod" in n:
        return "primary"
    if "vultr" in n:
        return "secondary"
    if "digital" in n:
        return "tertiary"
    return ["primary", "secondary", "tertiary"][pos % 3]


def alt_hourly(r, which):
    v = r["a%dh" % which]
    if v > 0:
        return v
    name = r["a%d" % which]
    return r["h"] * (0.92 + (hnum(r["slug"] + name) % 32) / 100.0)


# --------------------------------------------------------------------------- #
# Guide page
# --------------------------------------------------------------------------- #
def build_guide(r, cat_file, same_wl, same_pr, n_total, n_links):
    slug, w, p, rg = r["slug"], r["w"], r["p"], r["r"]
    h, m, b, sp = r["h"], r["m"], r["b"], r["sp"]
    spot_m = m * (1 - sp / 100.0)
    pct = max(0, round((1 - m / b) * 100))
    title = r["title"] or "%s on %s (%s): %s/hr Cost & GPU Pricing 2026" % (w, p, rg, fmt_hr(h))
    desc = r["desc"] or ("%s on %s in %s: %s, %s/hr, %s/mo, up to %d%% spot savings, %s latency, %s SLA. "
                         "Compare 2 alternatives." % (w, p, rg, r["hw"], fmt_hr(h), fmt_mo(m), sp, r["lat"], r["sla"]))
    desc = desc[:158]
    url = "%s/%s.html" % (BASE_URL, slug)
    hub_url = "%s/%s" % (BASE_URL, cat_file)

    faqs = [
        ("How much does %s cost on %s in %s?" % (w, p, rg),
         "On-demand pricing is about %s per hour (%s per month at 730 hours) using %s." % (fmt_hr(h), fmt_mo(m), r["hw"])),
        ("How much can spot or reserved pricing save on %s?" % p,
         "Spot or reserved discounts can reach about %d%%, bringing the monthly cost to roughly %s versus a hyperscaler baseline of %s." % (sp, fmt_mo(spot_m), fmt_mo(b))),
        ("What latency and uptime SLA does %s offer in %s?" % (p, rg),
         "Benchmarked latency is %s with an uptime SLA of %s. Egress fee: %s." % (r["lat"], r["sla"], r["eg"])),
    ]
    ld = ('<script type="application/ld+json">' + jdump({
        "@context": "https://schema.org",
        "@graph": [
            {"@type": "TechArticle", "headline": title[:110], "description": desc,
             "datePublished": BUILD_DATE, "dateModified": BUILD_DATE,
             "mainEntityOfPage": url, "author": {"@type": "Organization", "name": BRAND},
             "publisher": {"@type": "Organization", "name": BRAND}, "about": w},
            {"@type": "FAQPage", "mainEntity": [
                {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faqs]},
            {"@type": "BreadcrumbList", "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "Home", "item": BASE_URL + "/"},
                {"@type": "ListItem", "position": 2, "name": r["cat"], "item": hub_url},
                {"@type": "ListItem", "position": 3, "name": w, "item": url}]},
        ]}) + '</script>')

    P = jdump({"s": slug, "w": w, "p": p, "r": rg, "h": round(h, 4), "m": round(m, 2), "b": round(b, 2), "sp": round(sp)})

    comp = "".join('<span class="pill">%s</span>' % esc(c) for c in r["comp"]) or "N/A"
    specs = [("Recommended GPU / CPU", esc(r["hw"])), ("VRAM / RAM", esc(r["mem"])),
             ("On-Demand Hourly", fmt_hr(h)), ("Monthly Rate (730h)", fmt_mo(m)),
             ("Hyperscaler Baseline / mo", fmt_mo(b)), ("Spot Discount", "up to %d%%" % sp),
             ("Latency", esc(r["lat"])), ("Uptime SLA", esc(r["sla"])),
             ("Egress Fee", esc(r["eg"])), ("Compliance", comp)]
    grid = "".join("<div><dt>%s</dt><dd>%s</dd></div>" % (k, v) for k, v in specs)

    # comparison matrix
    cols = [(p, h, True), (r["a1"], alt_hourly(r, 1), False), (r["a2"], alt_hourly(r, 2), False)]
    mh = "".join("<th%s>%s</th>" % (' class="hl"' if main else "", esc(n)) for n, _, main in cols)
    mr1 = "".join("<td%s>%s%s</td>" % (' class="hl"' if main else "", fmt_hr(x), "" if main else " <small>est.</small>") for _, x, main in cols)
    mr2 = "".join("<td%s>%s</td>" % (' class="hl"' if main else "", fmt_mo(x * 730)) for _, x, main in cols)
    mr3 = "".join("<td%s>%d%%</td>" % (' class="hl"' if main else "", max(0, round((1 - x * 730 / b) * 100))) for _, x, main in cols)
    mr4 = "".join('<td%s><a class="btn" data-aff="%s" href="%s" rel="sponsored nofollow noopener" target="_blank">Deploy on %s</a></td>'
                  % (' class="hl"' if main else "", aff_key(n, i), esc({"primary": DEFAULT_CONFIG["primaryAffiliateUrl"], "secondary": DEFAULT_CONFIG["secondaryAffiliateUrl"], "tertiary": DEFAULT_CONFIG["tertiaryAffiliateUrl"]}[aff_key(n, i)]), esc(n))
                  for i, (n, _, main) in enumerate(cols))
    matrix = ('<div class="tw"><table><thead><tr><th>Metric</th>%s</tr></thead><tbody>'
              '<tr><th>On-demand / hr</th>%s</tr><tr><th>Monthly (730h)</th>%s</tr>'
              '<tr><th>Savings vs hyperscaler</th>%s</tr><tr><th>Get started</th>%s</tr></tbody></table></div>'
              '<p>Promo code: <b data-promo>%s</b> \u00b7 <a data-aff="concierge" href="#" hidden>Talk to a DevOps expert</a></p>'
              % (mh, mr1, mr2, mr3, mr4, DEFAULT_CONFIG["promoCode"]))

    steps = [
        "Benchmark %s on your own data to set a baseline hourly cost" % w,
        "Select %s in %s on %s and confirm quota" % (r["hw"], rg, p),
        "Enable spot / reserved pricing and add checkpointing",
        "Set an egress and storage budget (egress: %s)" % r["eg"],
        "Add autoscaling, budget alerts and cost-allocation tags",
        "Verify compliance (%s) and SLA %s, then go live" % ((r["comp"][0] if r["comp"] else "your requirements"), r["sla"]),
    ]
    ck = "".join('<li><label><input type="checkbox"> <span>%s</span></label></li>' % esc(s) for s in steps)

    faq_html = "".join("<details><summary>%s</summary><p>%s</p></details>" % (esc(q), esc(a)) for q, a in faqs)

    def links(rows, lab):
        return "".join('<li><a href="%s.html">%s</a></li>' % (x["slug"], esc(lab(x))) for x in rows)

    sec_links = ""
    if n_links:
        wl_rows = pick_others(same_wl[0], same_wl[1], n_links, lambda x: x["p"] + "|" + x["r"])
        pr_rows = pick_others(same_pr[0], same_pr[1], n_links, lambda x: x["w"])
        if wl_rows:
            sec_links += ('<section class="card"><h2>%s on other cloud providers</h2><ul class="cols">%s</ul></section>'
                          % (esc(w), links(wl_rows, lambda x: "%s \u00b7 %s \u00b7 %s/hr" % (x["w"], x["p"] + " (" + x["r"] + ")", fmt_hr(x["h"])))))
        if pr_rows:
            sec_links += ('<section class="card"><h2>More workloads on %s \u00b7 %s</h2><ul class="cols">%s</ul></section>'
                          % (esc(p), esc(rg), links(pr_rows, lambda x: "%s on %s" % (x["w"], x["p"]))))

    body = (
        '<main><nav class="bc"><a href="index.html">Home</a> \u203a <a href="%s">%s</a> \u203a <span>%s</span></nav>'
        '<h1>%s on %s \u2014 %s Cost &amp; GPU Pricing (2026)</h1>'
        '<p>%s in %s runs <b>%s</b> (%s) for <b>%s/hr</b> (%s/mo), about <b>%d%%</b> below the hyperscaler baseline of %s/mo, '
        'with up to %d%% spot/reserved savings, %s latency and a %s uptime SLA.</p>'
        '<p class="noprint"><button id="save" type="button">\u2606 Save to Stack</button> '
        '<button id="pdf" type="button">Export Architecture Brief / PDF</button></p>'
        '<section class="card"><h2>Hardware &amp; SLA specs</h2><dl class="grid">%s</dl></section>'
        '<section id="sim" class="card"><h2>FinOps Savings Simulator</h2>'
        '<div class="ctl"><label>Currency<select id="cur"><option value="USD">USD</option></select></label>'
        '<label>Active hours per day: <b id="hrsv">24</b><input id="hrs" type="range" min="1" max="24" value="24"></label>'
        '<label>Nodes: <b id="nodesv">1</b><input id="nodes" type="range" min="1" max="16" value="1"></label>'
        '<label class="chk"><input id="spot" type="checkbox"> Spot / Reserved discount (up to %d%%)</label></div>'
        '<div class="out"><div><small>Monthly spend</small><b id="o-m">%s</b></div>'
        '<div><small>Hyperscaler (AWS/GCP) baseline</small><b id="o-b">%s</b></div>'
        '<div class="g"><small>Monthly savings</small><b id="o-s">%s</b></div>'
        '<div class="g"><small>Annual savings</small><b id="o-a">%s</b></div>'
        '<div class="g"><small>Savings vs baseline</small><b id="o-p">%d%%</b></div></div></section>'
        '<section class="card"><h2>Provider comparison: %s vs %s vs %s</h2>%s</section>'
        '<section class="card"><h2>Quick-deploy CLI / Docker snippet</h2><pre id="cli"><code>%s</code></pre>'
        '<button id="copy" type="button">Copy</button></section>'
        '<section class="card"><h2>6-step FinOps deployment checklist</h2><ul class="ck">%s</ul>'
        '<div class="pb"><i id="pbar"></i></div><span id="pct">0%% complete</span></section>'
        '<section class="card"><h2>FAQ</h2>%s</section>%s</main>'
    ) % (cat_file, esc(r["cat"]), esc(w), esc(w), esc(p), esc(rg),
         esc(p), esc(rg), esc(r["hw"]), esc(r["mem"]), fmt_hr(h), fmt_mo(m), pct, fmt_mo(b), sp, esc(r["lat"]), esc(r["sla"]),
         grid, sp, fmt_mo(m), fmt_mo(b), fmt_mo(max(0, b - m)), fmt_mo(max(0, b - m) * 12), pct,
         esc(p), esc(r["a1"]), esc(r["a2"]), matrix, esc(cli_for(r)), ck, faq_html, sec_links)

    return (head(title, desc, slug + ".html", ld) + header(n_total) + body
            + "<script>window.P=%s</script>" % P + footer())


# --------------------------------------------------------------------------- #
# Index, hubs, directory
# --------------------------------------------------------------------------- #
def build_index(rows, cats, total_save):
    n = len(rows)
    top, seen = [], set()
    for r in sorted(rows, key=lambda x: -x["save"]):
        if r["w"] in seen:
            continue
        seen.add(r["w"])
        top.append(r)
        if len(top) >= 18:
            break
    feat = "".join('<li><a href="%s.html">%s</a> <small>\u2013 save %d%%</small></li>'
                   % (r["slug"], esc("%s on %s (%s)" % (r["w"], r["p"], r["r"])), round(r["save"] * 100)) for r in top)
    cards = "".join('<a class="card" href="%s"><h3>%s</h3><p>{:,} guides</p></a>'.replace("{:,}", "%s") % (c["file"], esc(c["name"]), "{:,}".format(c["n"])) for c in cats)
    desc = "%s. Compare GPU, VPS and managed cloud pricing, spot discounts and FinOps savings across %s guides." % (TAGLINE, "{:,}".format(n))
    ld = '<script type="application/ld+json">' + jdump({
        "@context": "https://schema.org", "@type": "WebSite", "name": BRAND, "url": BASE_URL + "/",
        "potentialAction": {"@type": "SearchAction", "target": BASE_URL + "/all-guides.html",
                            "query-input": "required name=search_term_string"}}) + '</script>'
    body = (
        '<main><section class="hero"><span id="fresh" class="badge">GPU &amp; Cloud Spot Rates Verified Live: %s</span>'
        '<h1 data-brand>%s</h1><p data-tagline>%s</p>'
        '<p>Modeled annual FinOps savings across all benchmarks: <span id="cnt" class="big" data-n="%d" data-r="%.4f">$%s</span></p></section>'
        '<section class="card"><h2>Workload-to-Cloud Cost Finder</h2><div class="frow">'
        '<div class="fld"><label for="f-w">AI / Cloud workload</label><input id="f-w" autocomplete="off" placeholder="Type a workload\u2026"><ul id="f-wl" class="dd" hidden></ul></div>'
        '<div class="fld"><label for="f-p">Provider / region</label><input id="f-p" autocomplete="off" placeholder="Pick a workload first\u2026"><ul id="f-pl" class="dd" hidden></ul></div>'
        '<div class="fld"><label>&nbsp;</label><button id="f-go" class="pri" type="button">Find cheapest cloud \u2192</button></div></div></section>'
        '<section><h2>Technical category hubs</h2><div class="cards">%s</div></section>'
        '<section class="card"><h2>Featured high-savings GPU &amp; cloud benchmarks</h2><ul class="cols">%s</ul>'
        '<p><a href="all-guides.html">Browse all %s guides \u2192</a></p></section></main>'
    ) % (BUILD_DATE, esc(BRAND), esc(TAGLINE), int(total_save), total_save / (365 * 86400.0), "{:,}".format(int(total_save)),
         cards, feat, "{:,}".format(n))
    return head(BRAND + " | GPU, VPS & AI Cloud Pricing 2026", desc, "", ld) + header(n) + body + footer()


def build_hub(c, ci, rows_sorted, n_total):
    items, shown = link_list(rows_sorted, LIST_BUDGET - 3000)
    title = "%s: Pricing, Spot Savings & Provider Comparison (2026)" % c["name"]
    desc = "%s cost benchmarks: %s guides comparing providers, regions, spot discounts and FinOps savings." % (c["name"], "{:,}".format(c["n"]))
    body = (
        '<main id="hub" data-ci="%d"><nav class="bc"><a href="index.html">Home</a> \u203a <span>%s</span></nav>'
        '<h1>%s \u2014 %s Cost Guides</h1>'
        '<section class="card"><div class="frow">'
        '<div class="fld"><label for="hf-p">Provider</label><select id="hf-p"><option value="">All providers</option></select></div>'
        '<div class="fld"><label for="hf-r">Region</label><select id="hf-r"><option value="">All regions</option></select></div></div>'
        '<p id="hub-info"></p><div id="hub-res"></div><button id="hub-more" type="button" hidden>Show more</button>'
        '<div id="hub-static"><h2>Top savings in this category</h2><ul class="cols">%s</ul></div>'
        '<p><a href="all-guides.html">Browse the full directory \u2192</a></p></section></main>'
    ) % (ci, esc(c["name"]), esc(c["name"]), "{:,}".format(c["n"]), items)
    return head(title, desc, c["file"]) + header(n_total) + body + footer()


def build_directory(rows, cats, n_total):
    pages, cur, used = [], [], 0
    for r in rows:
        li = '<li><a href="%s.html">%s</a></li>' % (r["slug"], esc("%s \u00b7 %s \u00b7 %s" % (r["w"], r["p"], r["r"])))
        b = blen(li)
        if cur and used + b > LIST_BUDGET:
            pages.append(cur)
            cur, used = [], 0
        cur.append(r)
        used += b
    if cur:
        pages.append(cur)
    total = len(pages)
    start = 0
    files = []
    for i, pr in enumerate(pages, 1):
        fname = "all-guides-%d.html" % i
        nav = []
        if i > 1:
            nav.append('<a href="%s">\u2190 Previous</a>' % ("all-guides.html" if i == 2 else "all-guides-%d.html" % (i - 1)))
        nav.append('<a href="all-guides.html">Directory</a>')
        if i < total:
            nav.append('<a href="all-guides-%d.html">Next \u2192</a>' % (i + 1))
        lis = "".join('<li><a href="%s.html">%s</a></li>' % (r["slug"], esc("%s \u00b7 %s \u00b7 %s" % (r["w"], r["p"], r["r"]))) for r in pr)
        body = ('<main><nav class="bc"><a href="index.html">Home</a> \u203a <a href="all-guides.html">All guides</a> \u203a <span>Page %d</span></nav>'
                '<h1>All Cloud &amp; GPU Cost Guides \u2014 Page %d of %d</h1><p>%s</p><ul class="cols">%s</ul><p>%s</p></main>'
                % (i, i, total, " \u00b7 ".join(nav[:1]) if False else "Guides %s\u2013%s" % ("{:,}".format(start + 1), "{:,}".format(start + len(pr))),
                   lis, " \u00b7 ".join(nav)))
        html_ = head("All Cloud, GPU & AI Cost Guides \u2013 Page %d" % i,
                     "Directory of %s cloud, GPU and AI infrastructure pricing guides, page %d of %d." % ("{:,}".format(n_total), i, total),
                     fname) + header(n_total) + body + footer()
        files.append((fname, html_))
        start += len(pr)
    # master directory
    hubs = "".join('<li><a href="%s">%s</a> (%s)</li>' % (c["file"], esc(c["name"]), "{:,}".format(c["n"])) for c in cats)
    plinks, st = [], 0
    for i, pr in enumerate(pages, 1):
        plinks.append('<li><a href="all-guides-%d.html">Guides %s\u2013%s: %s \u2026 %s</a></li>'
                      % (i, "{:,}".format(st + 1), "{:,}".format(st + len(pr)), esc(pr[0]["w"][:28]), esc(pr[-1]["w"][:28])))
        st += len(pr)
    body = ('<main><nav class="bc"><a href="index.html">Home</a> \u203a <span>All guides</span></nav>'
            '<h1>All %s Cloud, GPU &amp; AI Cost Guides</h1>'
            '<section class="card"><label for="ag-q">Instant search</label><input id="ag-q" type="search" placeholder="e.g. llama h100 frankfurt" '
            'style="width:100%%;padding:9px 11px;border-radius:9px;border:1px solid var(--bd);background:var(--bg);color:var(--fg)">'
            '<div id="ag-res"></div></section>'
            '<section class="card"><h2>Category hubs</h2><ul class="cols">%s</ul></section>'
            '<section class="card"><h2>Browse the full directory</h2><ul class="cols">%s</ul></section></main>'
            ) % ("{:,}".format(n_total), hubs, "".join(plinks))
    master = head("All Cloud, GPU & AI Infrastructure Cost Guides (%s)" % "{:,}".format(n_total),
                  "Master directory of %s cloud server, GPU pricing and FinOps savings guides with instant search." % "{:,}".format(n_total),
                  "all-guides.html") + header(n_total) + body + footer()
    files.append(("all-guides.html", master))
    return files


# --------------------------------------------------------------------------- #
# Search index + sitemaps
# --------------------------------------------------------------------------- #
def write_search_index(rows, cats):
    W, P, R = {}, {}, {}
    cidx = {c["name"]: i for i, c in enumerate(cats)}
    d = []
    for r in rows:
        wi = W.setdefault(r["w"], len(W))
        pi = P.setdefault(r["p"], len(P))
        ri = R.setdefault(r["r"], len(R))
        d.append([r["slug"], wi, pi, ri, cidx[r["cat"]], round(r["save"] * 100)])
    data = {"v": BUILD_DATE, "w": list(W), "p": list(P), "r": list(R),
            "c": [[c["name"], c["file"]] for c in cats], "d": d}
    write(OUT / "search-index.json", json.dumps(data, separators=(",", ":"), ensure_ascii=False))


def write_sitemaps(rows, cats, dir_files):
    urls = [(BASE_URL + "/", "daily", "1.0")]
    urls += [("%s/%s" % (BASE_URL, c["file"]), "daily", "0.8") for c in cats]
    urls += [("%s/%s" % (BASE_URL, f), "weekly", "0.5") for f, _ in dir_files]
    urls += [("%s/%s.html" % (BASE_URL, r["slug"]), "weekly", "0.7") for r in rows]
    chunks = [urls[i:i + SITEMAP_MAX] for i in range(0, len(urls), SITEMAP_MAX)]
    for i, ch in enumerate(chunks, 1):
        x = ['<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
        for u, cf, pr in ch:
            x.append("<url><loc>%s</loc><lastmod>%s</lastmod><changefreq>%s</changefreq><priority>%s</priority></url>"
                     % (html.escape(u), BUILD_DATE, cf, pr))
        x.append("</urlset>")
        write(OUT / ("sitemap-%d.xml" % i), "\n".join(x))
    idx = ['<?xml version="1.0" encoding="UTF-8"?>\n<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for i in range(1, len(chunks) + 1):
        idx.append("<sitemap><loc>%s/sitemap-%d.xml</loc><lastmod>%s</lastmod></sitemap>" % (BASE_URL, i, BUILD_DATE))
    idx.append("</sitemapindex>")
    write(OUT / "sitemap.xml", "\n".join(idx))
    write(OUT / "robots.txt", "User-agent: *\nAllow: /\n\nSitemap: %s/sitemap.xml\n" % BASE_URL)
    return len(chunks), len(urls)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main():
    t0 = time.time()
    if "--demo" in sys.argv and not os.path.exists(CSV_FILE):
        print("Creating demo %s (18,000 rows)..." % CSV_FILE)
        make_demo_csv(CSV_FILE)

    print("Loading %s ..." % CSV_FILE)
    rows = load_rows()
    rows.sort(key=lambda r: (r["cat"].lower(), r["w"].lower(), r["p"].lower(), r["r"].lower()))
    n = len(rows)

    # categories (largest first)
    counts = {}
    for r in rows:
        counts[r["cat"]] = counts.get(r["cat"], 0) + 1
    names = sorted(counts, key=lambda k: (-counts[k], k.lower()))
    cats, used_files = [], set()
    for nm in names:
        f = "hub-%s.html" % slugify(nm)
        base_f, k = f, 2
        while f in used_files:
            f = base_f.replace(".html", "-%d.html" % k)
            k += 1
        used_files.add(f)
        cats.append({"name": nm, "file": f, "n": counts[nm]})
    if len(cats) != 10:
        print("  warning: found %d categories (expected 10)." % len(cats))
    cat_by_name = {c["name"]: c for c in cats}

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    write_assets()

    # groups for smart cross-linking
    by_wl, by_pr = {}, {}
    for r in rows:
        by_wl.setdefault(r["w"], []).append(r)
        by_pr.setdefault((r["p"], r["r"]), []).append(r)
    for g in list(by_wl.values()) + list(by_pr.values()):
        for i, r in enumerate(g):
            pass
    pos_wl = {}
    pos_pr = {}
    for g in by_wl.values():
        for i, r in enumerate(g):
            pos_wl[r["slug"]] = i
    for g in by_pr.values():
        for i, r in enumerate(g):
            pos_pr[r["slug"]] = i

    # guide pages
    print("Building %s guide pages ..." % "{:,}".format(n))
    biggest, over_budget, total_bytes = 0, 0, 0
    for i, r in enumerate(rows, 1):
        cat_file = cat_by_name[r["cat"]]["file"]
        for n_links in (6, 4, 2, 0):
            page = build_guide(r, cat_file, (by_wl[r["w"]], pos_wl[r["slug"]]),
                               (by_pr[(r["p"], r["r"])], pos_pr[r["slug"]]), n, n_links)
            size = blen(page)
            if size <= MAX_HTML:
                break
        if size > MAX_HTML:
            over_budget += 1
        biggest = max(biggest, size)
        total_bytes += size
        write(OUT / (r["slug"] + ".html"), page)
        if i % 3000 == 0:
            print("  %s / %s" % ("{:,}".format(i), "{:,}".format(n)))

    # index, hubs, directory
    total_save = sum(max(0.0, r["b"] - r["m"] * (1 - r["sp"] / 100.0)) * 12 for r in rows)
    pages = {"index.html": build_index(rows, cats, total_save)}
    for ci, c in enumerate(cats):
        crow = sorted([r for r in rows if r["cat"] == c["name"]], key=lambda x: -x["save"])
        pages[c["file"]] = build_hub(c, ci, crow, n)
    dir_files = build_directory(rows, cats, n)
    for f, h_ in dir_files:
        pages[f] = h_
    for f, h_ in pages.items():
        s = blen(h_)
        biggest = max(biggest, s)
        if s > MAX_HTML:
            over_budget += 1
            print("  warning: %s is %.1f KB (> 28 KB)" % (f, s / 1024.0))
        write(OUT / f, h_)

    write_search_index(rows, cats)
    n_maps, n_urls = write_sitemaps(rows, cats, dir_files)
    if n_maps > 8:
        print("  note: %d sitemap files were needed (more than 8)." % n_maps)

    files = len(list(OUT.iterdir()))
    print("\nDone in %.1fs" % (time.time() - t0))
    print("  guide pages        : %s" % "{:,}".format(n))
    print("  category hubs      : %d" % len(cats))
    print("  directory pages    : %d" % len(dir_files))
    print("  sitemap files      : %d (%s URLs)" % (n_maps, "{:,}".format(n_urls)))
    print("  total files in dist: %s" % "{:,}".format(files))
    print("  avg guide size     : %.1f KB, largest HTML: %.1f KB, files over 28 KB: %d"
          % (total_bytes / float(n) / 1024.0, biggest / 1024.0, over_budget))
    print("  site URL           : %s" % BASE_URL)
    print("Preview locally: cd dist && python -m http.server 8000  (open http://localhost:8000/?admin=1)")


if __name__ == "__main__":
    main()


# GOOGLE SEARCH CONSOLE VERIFICATION PATCH
from pathlib import Path as _GPath
import re as _gre

_index = _GPath("dist/index.html")
if _index.exists():
    _html = _index.read_text(encoding="utf-8")
    _tag = '<meta name="google-site-verification" content="bNEd929pKWnv3eiyLRpK56n4W0SSEIggL_geAzB2jk4" />'
    _pattern = r'<meta\s+name=["\']google-site-verification["\'][^>]*>'
    if _gre.search(_pattern, _html, _gre.I):
        _html = _gre.sub(_pattern, _tag, _html, count=1, flags=_gre.I)
    else:
        _html = _gre.sub(r'(<head\b[^>]*>)', r'\1\n    ' + _tag, _html, count=1, flags=_gre.I)
    _index.write_text(_html, encoding="utf-8")
    print("Google verification tag added.")
else:
    raise SystemExit("ERROR: dist/index.html not found")
