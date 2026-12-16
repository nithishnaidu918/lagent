import asyncio
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import httpx
from fastapi.testclient import TestClient

from langent.api import create_app
from langent.models import Router
from langent.service import Service
from langent.store import Store


def uid():
    return str(uuid.uuid4())


class ScriptedGateway:
    """Fault injection transport; deterministic, not a real LLM."""
    demo = False
    cloud_configured = True

    def __init__(self):
        self.calls = []
        self.fail = set()
        self.partial_fail = set()

    async def stream(self, route, messages):
        self.calls.append((route, messages))
        if route in self.fail:
            raise httpx.ConnectError("injected disconnect")
        for word in ["First ", "second ", "third"]:
            await asyncio.sleep(.025)
            yield word
            if route in self.partial_fail:
                raise httpx.ReadError("injected mid-stream disconnect")


class Reliability(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "test.sqlite3")
        self.gateway = ScriptedGateway()
        self.service = Service(self.store, self.gateway, action_delay=.10)
        self.profile = uid()
        self.cid = self.store.create(self.profile)

    async def asyncTearDown(self):
        await self.service.shutdown()
        self.temp.cleanup()

    def submit(self, text, cid=None, allow=False, key=None):
        return self.service.submit(cid or self.cid, self.profile, key or uid(), text, allow)

    async def wait(self, cid=None):
        task = self.service.tasks.get(cid or self.cid)
        if task:
            await task
        return self.store.state(cid or self.cid, self.profile)

    async def test_01_interrupt_stream(self):
        old, _ = self.submit("Tell me a story")
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            first=self.store.state(self.cid,self.profile)["turns"][0]
            if first["response"]:
                break
            await asyncio.sleep(.005)
        self.assertTrue(first["response"])
        self.assertEqual(first["status"],"generating")
        self.submit("Say hello instead")
        state = await self.wait()
        self.assertEqual([t["status"] for t in state["turns"]], ["superseded", "completed"])
        self.assertEqual(state["turns"][0]["response"], "")
        self.assertFalse(self.store.partial(old["id"], "late token", "local"))
        self.assertFalse(self.store.finish(old["id"], "late completion", "local", 1))

    async def test_02_rahul_interrupt_action(self):
        first, _ = self.submit("Remind me to call Rahul at 6 PM")
        await asyncio.sleep(.025)
        self.submit("Actually, make that 7 PM")
        state = await self.wait()
        self.assertEqual(len(state["reminders"]), 1)
        self.assertIn("07:00 PM", state["reminders"][0]["display"])
        self.assertEqual([a["status"] for a in state["actions"]], ["executed", "invalidated"])
        self.assertFalse(self.store.finish(first["id"], "", "action", 1))

    async def test_03_concurrent_same_conversation(self):
        # Simultaneous DB requests from independent threads; assert the acceptance order, not timing.
        def begin(i):
            return self.store.begin(self.cid,self.profile,uid(),f"Remind me to do task {i} at 7 PM")[0]
        with ThreadPoolExecutor(max_workers=6) as executor:
            turns=list(executor.map(begin,range(6)))
        self.assertEqual(sorted(t["revision"] for t in turns),list(range(1,7)))
        with ThreadPoolExecutor(max_workers=6) as executor:
            committed=list(executor.map(lambda t:self.store.finish(t["id"],"","action",1),turns))
        self.assertEqual(sum(committed),1)
        state=self.store.state(self.cid,self.profile)
        self.assertEqual(len(state["reminders"]),1)
        self.assertEqual(sum(a["status"]=="invalidated" for a in state["actions"]),5)
        self.assertEqual(state["reminders"][0]["task"], max(turns,key=lambda t:t["revision"])["user_text"].split("to ")[1].split(" at")[0])

    async def test_04_network_failure_before_tokens(self):
        self.gateway.fail={"local"}
        self.submit("hello")
        state=await self.wait()
        self.assertEqual(state["turns"][0]["status"],"failed")
        self.assertIn("connection failed", state["turns"][0]["response"])
        self.assertEqual(state["actions"],[])
        self.assertEqual(len(self.gateway.calls),1)

    async def test_05_cloud_midstream_failure_fallback(self):
        self.gateway.partial_fail={"cloud"}
        self.submit("Compare local and cloud model architecture",allow=True)
        state=await self.wait()
        self.assertEqual([route for route,_ in self.gateway.calls],["cloud","local"])
        self.assertEqual(state["turns"][0]["route"],"local fallback")
        self.assertEqual(state["turns"][0]["response"],"First second third")
        self.assertEqual(state["actions"],[])

    async def test_06_duplicate_request_and_duplicate_commit(self):
        key=uid()
        turn,fresh=self.submit("Remind me to call Rahul at 6 PM",key=key)
        replay,duplicate=self.submit("Remind me to call Rahul at 6 PM",key=key)
        self.assertTrue(fresh);self.assertFalse(duplicate)
        self.assertEqual(turn["id"],replay["id"])
        with self.assertRaises(ValueError):
            self.submit("Remind me to call Rahul at 8 PM",key=key)
        state=await self.wait()
        self.assertFalse(self.store.finish(turn["id"],"","action",1))
        self.assertEqual(len(state["reminders"]),1)
        self.assertEqual(len(state["actions"]),1)
        self.assertFalse(self.submit("Remind me to call Rahul at 6 PM",key=key)[1])

    async def test_07_memory_across_conversations(self):
        self.submit("Remember my name is Nithish")
        await self.wait()
        other=self.store.create(self.profile)
        self.submit("What is my name?",other)
        state=await self.wait(other)
        self.assertEqual(state["turns"][0]["response"],"Name: Nithish")

    async def test_08_memory_conflicting_correction(self):
        self.submit("I live in Hyderabad");await self.wait()
        self.submit("Actually, I live in Bengaluru");await self.wait()
        other=self.store.create(self.profile)
        self.submit("Where do I live?",other)
        state=await self.wait(other)
        self.assertEqual(state["facts"][0]["version"],2)
        self.assertEqual(state["turns"][0]["response"],"City: Bengaluru")
        self.assertNotIn("Hyderabad",state["turns"][0]["response"])

    async def test_09_temporary_context(self):
        self.submit("I prefer tea");await self.wait()
        self.submit("For this chat, I prefer coffee");await self.wait()
        self.submit("What is my preference?")
        state=await self.wait()
        self.assertEqual(state["turns"][-1]["response"],"Preference: coffee")
        self.assertEqual(state["facts"][0]["value"],"tea")
        other=self.store.create(self.profile)
        self.submit("What is my preference?",other)
        state=await self.wait(other)
        self.assertEqual(state["turns"][0]["response"],"Preference: tea")

    async def test_10_concurrent_memory_writes_latest_wins(self):
        other=self.store.create(self.profile)
        a=self.store.begin(self.cid,self.profile,uid(),"My name is Old")[0]
        b=self.store.begin(other,self.profile,uid(),"My name is New")[0]
        self.store.finish(b["id"],"saved","memory",1,("name","New"))
        self.store.finish(a["id"],"saved","memory",1,("name","Old"))
        state=self.store.state(self.cid,self.profile)
        self.assertEqual(state["facts"][0]["value"],"New")
        self.assertIn("newer correction",state["turns"][0]["response"])

    async def test_11_stale_stop_and_profile_isolation(self):
        a,_=self.submit("hello")
        b,_=self.submit("another request")
        self.assertFalse(self.service.stop(self.cid,self.profile,a["revision"]))
        self.assertTrue(self.store.current(b["id"]))
        with self.assertRaises(KeyError):
            self.store.state(self.cid,uid())
        self.assertTrue(self.service.stop(self.cid,self.profile,b["revision"]))
        self.assertFalse(self.store.current(b["id"]))

    async def test_12_committed_reminder_correction(self):
        self.submit("Remind me to call Rahul at 6 PM")
        before=await self.wait()
        self.submit("Actually, make that 7 PM")
        held=self.store.state(self.cid,self.profile)
        self.assertEqual(held["reminders"][0]["status"],"held")
        after=await self.wait()
        self.assertEqual(len(after["reminders"]),1)
        self.assertEqual(before["reminders"][0]["id"],after["reminders"][0]["id"])
        self.assertIn("07:00 PM",after["reminders"][0]["display"])

    async def test_13_recovery_and_no_unsafe_retry(self):
        turn=self.store.begin(self.cid,self.profile,uid(),"Remind me to call Rahul at 6 PM")[0]
        self.store.recover()
        state=self.store.state(self.cid,self.profile)
        self.assertEqual(state["turns"][0]["status"],"interrupted")
        self.assertEqual(state["actions"][0]["status"],"invalidated")
        self.assertFalse(self.store.finish(turn["id"],"","action",1))
        self.assertEqual(state["reminders"],[])

    async def test_14_due_once(self):
        self.submit("Remind me to call Rahul at 6 PM")
        state=await self.wait()
        rid=state["reminders"][0]["id"]
        with self.store.tx() as db:
            db.execute("UPDATE reminders SET due_at=? WHERE id=?",((datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat(),rid))
        self.store.due()
        first=self.store.state(self.cid,self.profile)["reminders"][0]
        self.store.due()
        second=self.store.state(self.cid,self.profile)["reminders"][0]
        self.assertEqual(first["status"],"fired")
        self.assertEqual(first["fired_at"],second["fired_at"])

    async def test_15_history_and_relevant_memory_retrieval(self):
        self.submit("My name is Nithish");await self.wait()
        self.submit("I live in Hyderabad");await self.wait()
        self.submit("Explain how a name might be represented in a database");await self.wait()
        _,messages=self.gateway.calls[-1]
        self.assertIn("Nithish",messages[0]["content"])
        self.assertNotIn("Hyderabad",messages[0]["content"])
        self.assertTrue(any(m["content"]=="I live in Hyderabad" for m in messages))

    async def test_16_invalid_time_no_action(self):
        self.submit("Remind me to call Rahul at 28 PM")
        state=await self.wait()
        self.assertEqual(state["actions"],[])
        self.assertIn("1 to 12",state["turns"][0]["response"])

    async def test_17_router(self):
        self.assertEqual(Router.choose("hello",True,True),"local")
        self.assertEqual(Router.choose("Compare inference architectures",True,True),"cloud")
        self.assertEqual(Router.choose("Compare confidential documents",True,True),"local")
        self.assertEqual(Router.choose("Compare inference architectures",False,True),"local")
        self.assertEqual(Router.choose("Compare inference architectures",True,False),"local")

    async def test_18_independent_conversations(self):
        other=self.store.create(self.profile)
        self.submit("Remind me to do first task at 6 PM")
        self.submit("Remind me to do second task at 7 PM",other)
        await asyncio.gather(self.wait(),self.wait(other))
        state=self.store.state(self.cid,self.profile)
        self.assertEqual(len(state["reminders"]),2)
        self.assertEqual(state["turns"][0]["status"],"completed")

    async def test_20_delayed_browser_request_rejected(self):
        newer,_=self.service.submit(self.cid,self.profile,uid(),"Remind me to call Rahul at 7 PM",client_seq=2)
        with self.assertRaises(ValueError):
            self.service.submit(self.cid,self.profile,uid(),"Remind me to call Rahul at 6 PM",client_seq=1)
        state=await self.wait()
        self.assertEqual(state["client_seq"],2)
        self.assertEqual(len(state["turns"]),1)
        self.assertIn("07:00 PM",state["reminders"][0]["display"])


class APIIntegration(unittest.TestCase):
    def test_19_http_contract_and_static(self):
        with tempfile.TemporaryDirectory() as folder:
            app=create_app(Path(folder)/"api.sqlite3",ScriptedGateway(),.05)
            with TestClient(app) as client:
                profile=uid()
                self.assertEqual(client.get("/").status_code,200)
                self.assertIn("langent",client.get("/").text)
                self.assertEqual(client.get("/static/app.js").status_code,200)
                cid=client.post("/api/conversations",json={"profile":profile}).json()["conversation"]
                body={"profile":profile,"request_id":uid(),"text":"Remind me to call Rahul at 6 PM"}
                p=f"/api/conversations/{cid}"
                self.assertEqual(client.post(p+"/messages",json=body).status_code,202)
                self.assertTrue(client.post(p+"/messages",json=body).json()["replayed"])
                self.assertEqual(client.post(p+"/messages",json={**body,"text":"different"}).status_code,409)
                end=time.monotonic()+3
                while time.monotonic()<end:
                    state=client.get(p,params={"profile":profile}).json()
                    if state["turns"][0]["status"]=="completed":break
                    time.sleep(.03)
                self.assertEqual(len(state["reminders"]),1)
                self.assertEqual(client.get(p,params={"profile":uid()}).status_code,404)


if __name__=="__main__":
    unittest.main(verbosity=2)
