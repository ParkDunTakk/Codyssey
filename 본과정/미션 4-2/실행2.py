"""뉴스 요약 미션 설치 스크립트 (추가 패키지 필요 없음)
실행 전: Docker Desktop과 Ollama를 켜 두세요.  실행: python3 실행2.py
하는 일: 노션 DB 생성 -> n8n 실행 -> 노션 토큰/워크플로우 등록 -> 매일 09시 예약 켜기
"""
import getpass, json, os, re, shutil, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "올릴파일"
NOTION = os.environ.get("NOTION_API", "https://api.notion.com")
OLLAMA = os.environ.get("OLLAMA_API", "http://127.0.0.1:11434")
N8N = "http://127.0.0.1:5678"
IMAGE = "docker.n8n.io/n8nio/n8n"
CRED_ID, WF_ID = "notionNewsCred01", "newsSummaryFlow1"


def stop(msg):
    sys.exit("\n[멈춤] " + msg)


def call(url, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data, {"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def docker(*args, stdin=None, check=True):
    r = subprocess.run(["docker", *args], input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode:
        stop(f"docker {args[0]} 실패:\n{(r.stderr or r.stdout)[-800:]}")
    return r


def wait_n8n():
    for _ in range(90):
        try:
            call(N8N + "/healthz/readiness")  # 내부 DB 준비까지 끝나야 200
            return
        except (OSError, ValueError):
            time.sleep(2)
    stop("n8n이 켜지지 않아요. 'docker logs n8n' 내용을 확인하세요.")


def put(path, obj):
    docker("exec", "-i", "n8n", "sh", "-c", f"cat > {path}", stdin=json.dumps(obj))


def main():
    print("[1/5] Docker와 gemma4 확인")
    if not shutil.which("docker") or docker("info", check=False).returncode:
        stop("Docker가 꺼져 있거나 설치되지 않았어요. Docker Desktop을 켜고 다시 실행하세요.")
    try:
        names = [m["name"] for m in call(OLLAMA + "/api/tags")["models"]]
    except OSError:
        stop("Ollama에 연결할 수 없어요. Ollama를 켜고 다시 실행하세요.")
    gemma = [n for n in names if n.startswith("gemma4")]
    if not gemma:
        stop("gemma4가 없어요. 'ollama pull gemma4'를 먼저 실행하세요.")
    model = "gemma4:latest" if "gemma4:latest" in gemma else gemma[0]
    print("      모델:", model)

    print("[2/5] 노션 DB 만들기")
    token = getpass.getpass("      노션 토큰 붙여넣기 (화면에 안 보이는 게 정상): ").strip()
    page = input("      통합을 연결한 노션 페이지 링크: ").strip()
    m = re.search(r"[0-9a-f]{32}$", re.sub(r"[-/]", "", re.split(r"[?#]", page)[0]), re.I)
    if not m:
        stop("노션 페이지 링크가 아니에요. 페이지에서 '링크 복사'한 주소를 넣어 주세요.")
    auth = {"Authorization": "Bearer " + token, "Notion-Version": "2022-06-28"}
    try:
        kids = call(f"{NOTION}/v1/blocks/{m[0]}/children?page_size=100", headers=auth)["results"]
        old = [k["id"] for k in kids if k["type"] == "child_database" and k["child_database"]["title"] == "AI 뉴스 요약"]
        if old:
            db = call(f"{NOTION}/v1/databases/{old[-1]}", headers=auth)
        else:
            db = call(NOTION + "/v1/databases", {
                "parent": {"type": "page_id", "page_id": m[0]},
                "title": [{"type": "text", "text": {"content": "AI 뉴스 요약"}}],
                "properties": {"제목": {"title": {}}, "요약문": {"rich_text": {}}, "원문 링크": {"url": {}}, "발행일시": {"date": {}}},
            }, auth)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            stop("노션 토큰이 틀렸어요. 다시 복사해서 실행하세요.")
        if e.code == 404:
            stop("페이지를 찾을 수 없어요. 그 페이지의 ... > 연결에서 통합을 추가했는지 확인하세요.")
        stop(f"노션 오류 {e.code}: {e.read().decode(errors='replace')[:300]}")
    print("      기존 DB 사용:" if old else "      만든 DB:", db["url"])

    print("[3/5] n8n 실행 (처음이면 다운로드에 몇 분 걸려요)")
    if docker("container", "inspect", "n8n", check=False).returncode == 0:
        docker("start", "n8n")
    else:
        docker("run", "-d", "--name", "n8n", "-p", "127.0.0.1:5678:5678", "--add-host=host.docker.internal:host-gateway",
               "-e", "GENERIC_TIMEZONE=Asia/Seoul", "-e", "TZ=Asia/Seoul", "-v", "n8n_data:/home/node/.n8n", IMAGE)
    wait_n8n()

    print("[4/5] 노션 토큰과 워크플로우 등록")
    wf = json.loads((OUT / "워크플로우내보내기.json").read_text(encoding="utf-8"))
    wf["id"] = WF_ID
    for node in wf["nodes"]:
        if node["name"] == "설정":
            for a in node["parameters"]["assignments"]["assignments"]:
                a["value"] = {"notionDbLink": db["url"], "model": model}.get(a["name"], a["value"])
        if node["name"] in ("중복 확인", "노션 저장"):
            node["credentials"] = {"notionApi": {"id": CRED_ID, "name": "노션"}}
    try:
        put("/tmp/c.json", [{"id": CRED_ID, "name": "노션", "type": "notionApi", "data": {"apiKey": token}}])
        docker("exec", "n8n", "n8n", "import:credentials", "--input=/tmp/c.json")
    finally:
        docker("exec", "n8n", "rm", "-f", "/tmp/c.json", check=False)
    put("/tmp/w.json", wf)
    docker("exec", "n8n", "n8n", "import:workflow", "--input=/tmp/w.json")

    print("[5/5] 매일 09시 예약 켜기")
    if docker("exec", "n8n", "n8n", "publish:workflow", "--id=" + WF_ID, check=False).returncode:
        print("      자동으로 켜지 못했어요. n8n 화면에서 Publish를 눌러 주세요.")
    docker("restart", "n8n")
    wait_n8n()

    readme = OUT / "README.md"
    t = readme.read_text(encoding="utf-8")
    t = re.sub(r"<!--노션링크-->.*?<!--/노션링크-->", lambda _: f"<!--노션링크-->{db['url']}<!--/노션링크-->", t)
    readme.write_text(t.replace("`gemma4:latest`", f"`{model}`"), encoding="utf-8")
    print(f"\n완료! 아래 주소를 열어 계정을 만들고 Execute를 누르세요.\n{N8N}/workflow/{WF_ID}\nREADME에 노션 링크도 넣어 뒀어요.")


if __name__ == "__main__":
    main()
