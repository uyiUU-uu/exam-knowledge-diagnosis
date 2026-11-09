"""试点部署前只读检查；不启动容器、不写数据库。"""
import os, shutil, sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
def main():
    errors=[]; warnings=[]
    env=ROOT/".env"
    if not env.exists(): errors.append("缺少 .env：请由 .env.deploy.example 创建")
    else:
        values={}
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k,v=line.split("=",1);values[k.strip()]=v.strip()
        for key in ("POSTGRES_PASSWORD","AUTH_TOKEN_SECRET","CORS_ALLOW_ORIGINS"):
            if not values.get(key) or "replace-with" in values[key].lower(): errors.append(f"{key} 未设置")
        if len(values.get("AUTH_TOKEN_SECRET", ""))<32: errors.append("AUTH_TOKEN_SECRET 至少 32 字符")
        if values.get("CORS_ALLOW_ORIGINS"," ").startswith("http://"): warnings.append("生产 CORS 建议使用 HTTPS")
    if not shutil.which("docker"): errors.append("未检测到 docker 命令")
    if not (ROOT/"compose.yaml").exists(): errors.append("缺少 compose.yaml")
    for message in warnings: print("警告："+message)
    for message in errors: print("失败："+message)
    if errors: return 1
    print("部署前检查通过：可执行 docker compose up -d --build")
    return 0
if __name__=="__main__": raise SystemExit(main())
