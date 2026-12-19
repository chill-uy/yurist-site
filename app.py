from flask import Flask, render_template, request, jsonify
from pathlib import Path
import json, re, sys, os, urllib.request, urllib.error

def find_app_folder():
    candidates = []
    if globals().get("__file__"):
        candidates.append(Path(__file__).resolve().parent)
    if sys.argv and sys.argv[0]:
        try: candidates.append(Path(sys.argv[0]).resolve().parent)
        except (OSError, RuntimeError): pass
    candidates.append(Path.cwd().resolve())
    for folder in candidates:
        if (folder / "articles.json").is_file(): return folder
    raise FileNotFoundError("Не найден articles.json. Распакуйте весь архив и запустите start_windows.bat.")

BASE = find_app_folder()
DATA = json.loads((BASE / "articles.json").read_text(encoding="utf-8"))
ARTICLES, SYNONYMS, SCENARIOS = DATA["articles"], DATA["synonyms"], DATA["scenarios"]
app = Flask(__name__, template_folder=str(BASE / "templates"), static_folder=str(BASE / "static"))
OLLAMA_URL = os.environ.get("YURIST_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("YURIST_MODEL", "qwen2.5:7b")

STOP = set("и в во на за по с со к ко от до из у о об при для что как это мне меня мой моя мы вы он она они если но или а уже был была быть можно нужно хочу чтобы".split())

def tokens(text):
    words = re.findall(r"[а-яёa-z0-9]+", text.lower().replace("ё", "е"))
    result = set()
    for word in words:
        if len(word) < 3 or word in STOP: continue
        result.add(word)
        for ending in ("иями","ями","ами","ого","ему","ыми","ими","ать","ять","ить","ешь","ете","ют","ут","ала","али","ов","ев","ам","ям","ах","ях","ом","ем","ой","ый","ий","ая","яя","ое","ее","ые","ие","ую","юю","ы","и","а","я","у","ю","е"):
            if len(word) > len(ending) + 3 and word.endswith(ending):
                result.add(word[:-len(ending)]); break
    return result

def expanded_query(query):
    q = tokens(query)
    # Normalize ё/е and punctuation before checking multi-word aliases.
    lower = re.sub(r"[^а-яёa-z0-9]+", " ", query.lower().replace("ё", "е"))
    padded = " " + re.sub(r"\s+", " ", lower).strip() + " "
    for key, variants in SYNONYMS.items():
        normalized_key = re.sub(r"[^а-яёa-z0-9]+", " ", key.lower().replace("ё", "е"))
        needle = " " + re.sub(r"\s+", " ", normalized_key).strip() + " "
        if needle.strip() and needle in padded:
            q |= tokens(" ".join(variants))
    return q

def search_articles(query, code_filter="all", limit=30):
    q = expanded_query(query); found=[]
    for article in ARTICLES:
        if code_filter != "all" and article.get("short","Конституция РФ") != code_filter: continue
        title, keys, summary = tokens(article["title"]), tokens(article["keywords"]), tokens(article["summary"])
        overlap = q & (title | keys | summary)
        if not overlap: continue
        score = len(overlap)*2 + len(q & title)*5 + len(q & keys)*3
        found.append({"number":article["n"],"title":article["title"],"code":article.get("short","Конституция РФ"),
                      "summary":article["summary"],"score":score,"matched":sorted(overlap)})
    return sorted(found,key=lambda x:(-x["score"],x["code"],str(x["number"])))[:limit]

def advice_for(query, results):
    q=query.lower()
    scored=[(sum(1 for key in s["keys"] if key in q),s) for s in SCENARIOS]
    scored=[x for x in scored if x[0]>0]
    if scored:
        scored.sort(key=lambda x:(-x[0],x[1]["name"])); s=scored[0][1]
        return {"name":s["name"],"steps":s["steps"],"articles":s.get("arts",[])}
    if results:
        return {"name":"Общий порядок действий","steps":[
            "Сохраните договоры, заявления, ответы, переписку и другие документы.",
            "Составьте хронологию событий с датами и участниками.",
            "Запросите важные объяснения и решения в письменной форме.",
            "Проверьте сроки обращения и актуальную редакцию применимых норм.",
            "При риске пропуска срока или серьёзных последствиях обратитесь к профильному юристу."
        ],"articles":[x["number"] for x in results[:4]]}
    return None

def ollama_request(path, payload=None, timeout=180):
    data = None if payload is None else json.dumps(payload,ensure_ascii=False).encode("utf-8")
    req=urllib.request.Request(OLLAMA_URL+path,data=data,headers={"Content-Type":"application/json"} if data else {})
    with urllib.request.urlopen(req,timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))

@app.get("/")
def index(): return render_template("index.html",count=len(ARTICLES))

@app.post("/api/search")
def api_search():
    data=request.get_json(silent=True) or {}; query=(data.get("problem") or "").strip()
    if len(query)<8: return jsonify(error="Опишите ситуацию подробнее — хотя бы одним предложением."),400
    if len(query)>4000: return jsonify(error="Сократите описание до 4000 символов."),400
    results=search_articles(query,(data.get("code") or "all").strip())
    return jsonify(results=results,advice=advice_for(query,results),count=len(ARTICLES))

@app.get("/api/ai-status")
def ai_status():
    try:
        info=ollama_request("/api/tags",timeout=4)
        models=[m.get("name","") for m in info.get("models",[])]
        loaded=any(m==OLLAMA_MODEL or m.startswith(OLLAMA_MODEL.split(":")[0]+":") for m in models)
        return jsonify(available=True,model=OLLAMA_MODEL,models=models,model_installed=loaded,
                       message="Локальный сервис Ollama доступен." if loaded else "Ollama запущен, но выбранная модель не установлена.")
    except Exception:
        return jsonify(available=False,model=OLLAMA_MODEL,model_installed=False,
                       message="Ollama не найден. Установите Ollama, запустите его и загрузите модель.")

@app.post("/api/consult")
def api_consult():
    data=request.get_json(silent=True) or {}
    question=(data.get("message") or "").strip()
    history=data.get("history") or []
    if len(question)<3: return jsonify(error="Напишите вопрос для консультации."),400
    if len(question)>6000: return jsonify(error="Сократите вопрос до 6000 символов."),400
    if not isinstance(history,list): history=[]
    history=history[-10:]
    retrieved=search_articles(question,limit=12)
    if not retrieved and history:
        prior=" ".join(str(x.get("content","")) for x in history[-4:] if isinstance(x,dict))
        retrieved=search_articles(prior+" "+question,limit=12)
    context="\n".join(f"- {a['code']}, статья {a['number']}: {a['title']}. Краткая карточка: {a['summary']} (ключевые слова: {a['matched']})" for a in retrieved)
    if not context: context="Поиск по текущей подборке из 164 карточек не дал совпадений."
    system_prompt = """Ты — русскоязычный справочный ИИ-помощник по праву Российской Федерации. Не выдавай себя за адвоката или государственного органа.
ОБЯЗАТЕЛЬНЫЕ ПРАВИЛА:
1) Используй предоставленные карточки только как подсказки для поиска. Это НЕ полный текст закона и НЕ подтверждение актуальности редакции.
2) Никогда не выдумывай номера статей, части, пункты, сроки, санкции, судебные решения или цитаты. Если точного источника нет в контексте — прямо скажи, что его нужно проверить.
3) Отделяй установленные пользователем факты от предположений. Если не хватает фактов, сначала задай до 3 коротких уточняющих вопросов либо обозначь допущения.
4) Для каждого правового вывода указывай точный источник только если он есть в карточках; иначе пиши «нужна проверка нормы». Не называй краткое описание дословным текстом закона.
5) Давай практичные, осторожные рекомендации: какие документы сохранить, куда обратиться, какие сроки срочно проверить. Не гарантируй исход дела.
6) При угрозе жизни, насилии, задержании или близком процессуальном сроке укажи на необходимость немедленной помощи компетентных служб/адвоката.
7) Не проси присылать паспортные данные, адреса, банковские реквизиты и другие лишние персональные данные.
Формат ответа: Краткий вывод; Что важно уточнить; Возможные нормы (с пометкой о проверке); Практические шаги; Что проверить у юриста. Пиши понятно, без канцелярита."""
    messages=[{"role":"system","content":system_prompt+"\n\nКарточки базы приложения:\n"+context}]
    for item in history:
        if isinstance(item,dict) and item.get("role") in ("user","assistant") and isinstance(item.get("content"),str):
            messages.append({"role":item["role"],"content":item["content"][:5000]})
    messages.append({"role":"user","content":question})
    try:
        result=ollama_request("/api/chat",{"model":OLLAMA_MODEL,"messages":messages,"stream":False,
                                            "options":{"temperature":0.2,"num_ctx":8192}},timeout=240)
        answer=result.get("message",{}).get("content","").strip()
        if not answer: raise RuntimeError("Модель вернула пустой ответ.")
        return jsonify(answer=answer,matched=retrieved,model=OLLAMA_MODEL,local=True)
    except urllib.error.URLError:
        return jsonify(error="Не удалось подключиться к Ollama. Убедитесь, что Ollama запущен и модель загружена."),503
    except Exception as exc:
        return jsonify(error="Ошибка локальной нейросети: "+str(exc)[:300]),503

@app.get("/health")
def health():
    return jsonify(status="ok",articles=len(ARTICLES),codes=len({a.get("short") for a in ARTICLES}),
                   ai="local Ollama",model=OLLAMA_MODEL)

if __name__=="__main__":
    print("Юрист запущен: http://127.0.0.1:5000")
    app.run(host="127.0.0.1",port=5000,debug=False)
