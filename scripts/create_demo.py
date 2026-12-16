"""Capture real in-process API state and render an annotated demonstration MP4.

Requires Pillow and FFmpeg on PATH. No local/cloud LLM connection is required;
the ordinary response transport is visibly identified as simulation.
Run: python -m scripts.create_demo
"""
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from fastapi.testclient import TestClient
from langent.api import create_app
from langent.models import ModelGateway, Router

ROOT=Path(__file__).resolve().parents[1]
DOCS=ROOT/"docs"
OUT=ROOT/"dist"
W,H=1280,720
INK="#182936"; MUTED="#607584"; NAV="#172635"; TEAL="#167d70"
BACK="#f4f6f7"; LINE="#dce2e5"; WHITE="#ffffff"; LIGHT="#e3f0ed"


def font(size,bold=False):
    for name in (["C:/Windows/Fonts/segoeuib.ttf","/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"] if bold
                 else ["C:/Windows/Fonts/segoeui.ttf","/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]):
        if Path(name).exists():return ImageFont.truetype(name,size)
    return ImageFont.load_default()


def wrap(draw,text,f,max_width):
    lines=[]
    for paragraph in text.splitlines():
        line=""
        for word in paragraph.split():
            candidate=(line+" "+word).strip()
            if draw.textlength(candidate,font=f)>max_width and line:
                lines.append(line);line=word
            else:line=candidate
        lines.append(line)
    return lines


def paragraph(draw,x,y,text,size=22,color=INK,max_width=700,bold=False,max_lines=4):
    f=font(size,bold)
    lines=wrap(draw,text,f,max_width)
    if len(lines)>max_lines:lines=lines[:max_lines-1]+[lines[max_lines-1]+" …"]
    for line in lines:
        draw.text((x,y),line,font=f,fill=color);y+=size+8
    return y


def rect(draw,box,fill=WHITE,outline=LINE,r=10):
    draw.rounded_rectangle(box,radius=r,fill=fill,outline=outline,width=1)


def header(title,subtitle):
    im=Image.new("RGB",(W,H),BACK);d=ImageDraw.Draw(im)
    d.rectangle((0,0,W,90),fill=NAV)
    rect(d,(36,23,84,71),"#87d4c2",None,10)
    d.text((52,26),"L",font=font(30,True),fill=NAV)
    d.text((102,22),"langent",font=font(30,True),fill=WHITE)
    d.text((102,56),"RECORDED API WALKTHROUGH",font=font(12,True),fill="#b8cbd4")
    d.text((880,39),"Offline simulation transport",font=font(17),fill="#f6dca6")
    d.text((40,112),title,font=font(34,True),fill=INK)
    paragraph(d,42,158,subtitle,20,MUTED,1195,max_lines=2)
    return im,d


def badge(d,x,y,status):
    colors={"completed":("#dceee6","#1a6c56"),"executed":("#dceee6","#1a6c56"),
            "scheduled":("#dceee6","#1a6c56"),"generating":("#f8ebcc","#72571e"),
            "pending":("#f8ebcc","#72571e"),"superseded":("#f0e4df","#8c5439"),
            "invalidated":("#f0e4df","#8c5439")}
    bg,fg=colors.get(status,("#e6edf0","#4d6572"))
    width=int(d.textlength(status.upper(),font=font(13,True)))+22
    rect(d,(x,y,x+width,y+26),bg,None,5)
    d.text((x+11,y+4),status.upper(),font=font(13,True),fill=fg)


def state_frame(title,subtitle,state,footer,show_last=2):
    im,d=header(title,subtitle)
    rect(d,(40,220,798,636))
    rect(d,(818,220,1240,636))
    d.text((62,239),"Conversation",font=font(22,True),fill=INK)
    d.text((650,245),f"REV {state['revision']}",font=font(14,True),fill=TEAL)
    y=280
    for t in state["turns"][-show_last:]:
        rect(d,(65,y,773,y+46),LIGHT,None,8)
        paragraph(d,78,y+10,t["user_text"],20,INK,675,max_lines=1)
        y+=57
        badge(d,66,y,t["status"])
        d.text((255,y+4),t["route"] or "coordinator",font=font(16),fill=MUTED)
        y+=35
        response=t["response"] or ("Discarded; older revision cannot commit." if t["status"]=="superseded" else "Awaiting validation…")
        y=paragraph(d,68,y,response,19,INK,690,max_lines=3)+12
        if y>548:break
    d.text((838,239),"Durable state",font=font(22,True),fill=INK)
    y=280
    for a in state["actions"][:2]:
        data=json.loads(a["payload"])
        d.text((840,y),f"Action · revision {a['revision']}",font=font(17,True),fill=INK);y+=23
        paragraph(d,840,y,data.get("display","Cancel reminder"),16,MUTED,384,max_lines=1);y+=24
        badge(d,840,y,a["status"]);y+=35
    for r in state["reminders"][:1]:
        d.text((840,y),"Reminder · "+r["status"],font=font(17,True),fill=TEAL);y+=24
        y=paragraph(d,840,y,r["task"]+" · "+r["display"],17,INK,380,max_lines=2)+9
    for fact in state["facts"][:4]:
        d.text((840,y),fact["key"].upper()+f"  ·  v{fact['version']}",font=font(14,True),fill=MUTED);y+=19
        y=paragraph(d,840,y,fact["value"],20,INK,380,max_lines=1)+9
        if y>588:break
    if not (state["actions"] or state["reminders"] or state["facts"]):
        paragraph(d,840,y,"No durable actions or facts.",20,MUTED,380)
    d.rectangle((0,660,W,H),fill=NAV)
    paragraph(d,40,677,footer,19,WHITE,1190,max_lines=1)
    return im


def info_frame(title,subtitle,items,footer):
    im,d=header(title,subtitle)
    y=223
    for label,detail in items:
        rect(d,(40,y,1240,y+110))
        d.text((65,y+15),label,font=font(24,True),fill=TEAL)
        paragraph(d,65,y+51,detail,20,INK,1148,max_lines=2)
        y+=122
    d.rectangle((0,660,W,H),fill=NAV)
    paragraph(d,40,677,footer,19,WHITE,1190,max_lines=1)
    return im


def main():
    OUT.mkdir(exist_ok=True)
    os.environ["LANGENT_DEMO"]="1"
    trace=[];scenes=[]
    with tempfile.TemporaryDirectory() as tmp:
        gateway=ModelGateway()
        app=create_app(Path(tmp)/"demo.sqlite3",gateway,1.0)
        with TestClient(app) as client:
            profile=str(uuid.uuid4())
            def new():
                return client.post("/api/conversations",json={"profile":profile}).json()["conversation"]
            def send(cid,text,request_id=None):
                body={"profile":profile,"request_id":request_id or str(uuid.uuid4()),"text":text}
                res=client.post(f"/api/conversations/{cid}/messages",json=body)
                res.raise_for_status()
                return res.json(),body
            def state(cid):
                return client.get(f"/api/conversations/{cid}",params={"profile":profile}).json()
            def wait(cid,pred=lambda s:s["turns"][-1]["status"]!="generating"):
                deadline=time.monotonic()+12
                while time.monotonic()<deadline:
                    s=state(cid)
                    if pred(s):return s
                    time.sleep(.035)
                raise RuntimeError("Demo state timed out")
            def capture(title,subtitle,s,footer,seconds=6,show_last=2):
                trace.append({"scene":title,"state":s})
                scenes.append((state_frame(title,subtitle,s,footer,show_last),seconds))
            scenes.append((info_frame("Interruption-safe conversational AI",
                "A working prototype with real FastAPI and SQLite state captured through the in-process API.",
                [("Revision protection","A newer instruction invalidates unfinished work before any replacement can commit."),
                 ("Deterministic effects","Reminders and memory are handled by the transaction layer, not by generated model text."),
                 ("Transparent evaluation","The demo uses the offline streaming simulator. Live LLM adapters exist but were not reachable in this environment.")],
                "Demonstration of actual captured backend states, not a live browser screen recording."),7))
            cid=new();send(cid,"Explain how AI agents work")
            s=wait(cid,lambda a:bool(a["turns"][-1]["response"]))
            capture("1. Interrupt a streaming response","The first turn has received text from the labelled simulation transport.",s,
                    "The assistant is generating; the next user instruction can arrive immediately.",5)
            send(cid,"Actually, summarize it in one sentence")
            s=wait(cid)
            assert s["turns"][0]["status"]=="superseded" and not s["turns"][0]["response"]
            capture("2. Only the newer response survives","The old generation was cancelled and its partial content cleared.",s,
                    "A stale worker cannot write a token or complete after revision 2 is accepted.",6)
            cid=new();send(cid,"Remind me to call Rahul at 6 PM")
            s=wait(cid,lambda a:a["actions"] and a["actions"][0]["status"]=="pending")
            capture("3. Prepare the 6 PM reminder","The action is staged as pending. No reminder has been committed yet.",s,
                    "The action ledger is real; the model has no authority to execute it.",5)
            _,body=send(cid,"Actually, make that 7 PM")
            s=wait(cid)
            assert len(s["reminders"])==1 and "07:00 PM" in s["reminders"][0]["display"]
            capture("4. Replace with 7 PM","The 6 PM action is invalidated; only revision 2 executed.",s,
                    "Exactly one scheduled reminder exists: call Rahul at 7 PM IST.",7)
            replay=client.post(f"/api/conversations/{cid}/messages",json=body).json()
            assert replay["replayed"] and len(state(cid)["reminders"])==1
            scenes.append((info_frame("5. A duplicate submission is safe",
                "The exact same message request ID was submitted again to the real API.",
                [("API replay flag",f"replayed = {str(replay['replayed']).lower()}"),
                 ("Same turn identifier",replay["turn"]["id"]),
                 ("Durable effect",f"{len(state(cid)['actions'])} action records (one invalidated, one executed); {len(state(cid)['reminders'])} reminder.")],
                "A lost acknowledgement can be retried with the same key without executing a second action."),6))
            cid=new();send(cid,"Remember my name is Nithish");wait(cid)
            cid=new();send(cid,"What is my name?");s=wait(cid)
            capture("6. Persistent memory across chats","A fresh conversation retrieved the previously saved name.",s,
                    "Persistent profile facts are independent of a single conversation.",5,1)
            cid=new();send(cid,"I live in Hyderabad");wait(cid);send(cid,"Actually, I live in Bengaluru");wait(cid)
            cid=new();send(cid,"Where do I live?");s=wait(cid)
            capture("7. Correct conflicting information","A fresh conversation reads the latest city value, version 2.",s,
                    "The historical value is retained for audit, but not returned as the current fact.",6,1)
            cid=new();send(cid,"I prefer tea");wait(cid);send(cid,"For this chat, I prefer coffee");wait(cid)
            send(cid,"What is my preference?");s=wait(cid)
            capture("8. Temporary context","Coffee overrides tea for this conversation only.",s,
                    "The durable preference remains tea, as visible in the stored profile.",5)
            cid=new();send(cid,"What is my preference?");s=wait(cid)
            capture("9. New conversation, original preference","Temporary overrides disappear across conversation boundaries.",s,
                    "The new conversation retrieves tea from persistent memory.",5,1)
            decisions=[(t,Router.choose(t,True,True)) for t in ("Hello","Compare local and cloud model architecture","Compare confidential documents")]
            trace.append({"route_decisions":decisions})
            scenes.append((info_frame("10. Hybrid inference routing",
                "Actual policy decisions from Router.choose, with cloud configured and consent enabled hypothetically.",
                [(text,route.upper()) for text,route in decisions],
                "Cloud inference requires explicit consent. The app defaults to local."),6))
            scenes.append((info_frame("11. Reliability evaluation",
                "Automated tests run against SQLite and the in-process FastAPI application.",
                [("20 / 20 tests passed","Six simultaneous same-conversation requests produced one valid commit; stale action and token writes rejected."),
                 ("Fault injection","Local connection failure and mid-cloud-stream failure handled without creating actions or duplicating text."),
                 ("Remaining verification","Start Ollama and run scripts.live_smoke outside the restricted environment to test real inference.")],
                "See docs/TESTING_REPORT.md and docs/test-output.txt for the observed test run."),7))
    (DOCS/"demo-trace.json").write_text(json.dumps(trace,indent=2,ensure_ascii=False),encoding="utf-8")
    if not shutil.which("ffmpeg"):
        raise RuntimeError("FFmpeg must be installed and on PATH to encode the demo")
    with tempfile.TemporaryDirectory(dir=OUT) as tmp:
        tmp=Path(tmp); entries=[]
        for n,(frame,duration) in enumerate(scenes):
            file=tmp/f"frame{n:02d}.png";frame.save(file)
            entries.extend([f"file '{file.name}'",f"duration {duration}"])
        entries.append(f"file 'frame{len(scenes)-1:02d}.png'")
        (tmp/"frames.txt").write_text("\n".join(entries),encoding="utf-8")
        subprocess.run(["ffmpeg","-hide_banner","-loglevel","error","-y","-f","concat","-safe","0",
                        "-i",str(tmp/"frames.txt"),"-vf","fps=25,format=yuv420p","-c:v","libx264",
                        "-crf","20","-movflags","+faststart",str(OUT/"Langent_Demo.mp4")],check=True)
    print("Created",OUT/"Langent_Demo.mp4")


if __name__=="__main__":
    main()
