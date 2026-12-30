import json
import os
import subprocess
import tempfile
import sys
import unittest
from unittest.mock import patch
from agent import Action, parse_action, run_objective, run_agent, same_for_approval
from PIL import Image as PILImage, ImageDraw

class Image:
    width, height, size = 800, 600, (800,600)
    def __init__(self, value=0):
        self.value = value
    def resize(self, _): return self
    def convert(self, _): return self
    def tobytes(self): return bytes([self.value])

def response(kind, **kwargs):
    return json.dumps({"kind":kind,"reason":"test", **kwargs})

class Parse(unittest.TestCase):
    def test_click(self):
        action = parse_action(response("click",x=799,y=599),800,600)
        self.assertEqual(action.args,(799,599))
        self.assertTrue(action.approval)
    def test_drag(self):
        self.assertEqual(parse_action(response("drag",x=0,y=0,x2=799,y2=599),800,600).args,(0,0,799,599))
    def test_approval_material_change(self):
        before=PILImage.new("RGB",(800,600),"white")
        blink=before.copy()
        ImageDraw.Draw(blink).line((300,300,300,320),fill="black")
        typ=parse_action(response("type",text="hello"),800,600)
        click=parse_action(response("click",x=100,y=100),800,600)
        self.assertTrue(same_for_approval(before,blink,typ))
        self.assertTrue(same_for_approval(before,blink,click))
        target=before.copy()
        ImageDraw.Draw(target).rectangle((95,95,105,105),fill="red")
        self.assertFalse(same_for_approval(before,target,click))
        self.assertFalse(same_for_approval(before,target,typ))
        changed=before.copy()
        changed.info["ifart_active_window"]="new"
        self.assertFalse(same_for_approval(before,changed,typ))
    def test_bad_actions(self):
        invalid = [response("click",x=800,y=0),response("click",x=True,y=0),
                   response("drag",x=0,y=0,x2=-1,y2=1),response("press",key="alt+f2"),
                   response("press",key="ctrl+alt+t"),response("press",key="ctrl+alt+delete"),
                   response("type",text="foo\nbar"),response("scroll",amount=0),
                   response("wait",seconds=0),response("wait",seconds=6),
                   response("click",x=0,y=0,unexpected="field"),response("shell",command="pwd"),
                   response("type",text="\x1b"),response("press",key="ctrl+ctrl+a"),
                   '{"kind":"done","kind":"stop","reason":"x"}', "[1,2]", "not-json"]
        for raw in invalid:
            with self.subTest(raw=raw):
                with self.assertRaises((ValueError,TypeError)):
                    parse_action(raw,800,600)
    def test_keys(self):
        self.assertFalse(parse_action(response("press",key="shift+tab"),800,600).approval)
        self.assertTrue(parse_action(response("press",key="enter"),800,600).approval)
        self.assertTrue(parse_action(response("press",key="ctrl+l"),800,600).approval)
    def test_text_unicode_and_redaction(self):
        a=parse_action(response("type",text="Grüße"),800,600)
        self.assertEqual(a.args,("Grüße",))
        self.assertNotIn("Grüße",a.summary())

class Loop(unittest.TestCase):
    def run_fixture(self,responses,allow=True,stop=lambda:False,max_steps=40,screens=None):
        sequence=iter(responses)
        screen=iter(screens) if screens is not None else None
        actions, notes, approvals, received=[],[],[],[]
        def capture():
            return next(screen) if screen else Image(0)
        def decide(image, obj, history):
            received.append(history)
            return next(sequence)
        def confirm(action):
            approvals.append(action)
            return allow
        result = run_objective("create folder",max_steps=max_steps,
                               capture=capture,decide=decide,execute=actions.append,
                               confirm=confirm,notify=notes.append,stop=stop,delay=0)
        return result,actions,notes,approvals,received
    def test_approval_workflow(self):
        status, actions, notes, approvals, history = self.run_fixture([
            response("click",x=200,y=300),response("type",text="test folder"),response("done")])
        self.assertEqual(status,"done")
        self.assertEqual([x.kind for x in actions],["click","type"])
        self.assertEqual(len(approvals),2)
        self.assertIn("CLICK",history[1][0])
        self.assertNotIn("test folder"," ".join(history[-1]))
        self.assertIn("Model reports completion",notes[-1])
    def test_deny(self):
        status, actions, notes, approvals, _ = self.run_fixture([response("click",x=1,y=2)],allow=False)
        self.assertEqual(status,"paused")
        self.assertFalse(actions)
        self.assertEqual(len(approvals),1)
    def test_stale_screen(self):
        status,actions,notes,_,_=self.run_fixture([response("click",x=1,y=2),response("stop")],
            screens=[Image(1),Image(2),Image(2)])
        self.assertEqual(status,"paused")
        self.assertFalse(actions)
        self.assertTrue(any("changed while waiting" in n for n in notes))
    def test_cancel_before_capture(self):
        status, actions, *_ = self.run_fixture([],stop=lambda:True)
        self.assertEqual(status,"cancelled")
        self.assertFalse(actions)
    def test_bad_response_limit(self):
        status,actions,*_=self.run_fixture(["bad"]*3)
        self.assertEqual(status,"failed")
        self.assertFalse(actions)
    def test_max_steps(self):
        status,actions,*_=self.run_fixture([response("wait",seconds=1)]*2,max_steps=2)
        self.assertEqual(status,"limit")
        self.assertEqual(len(actions),2)
    def test_stall(self):
        status,actions,*_=self.run_fixture([response("wait",seconds=1)]*5)
        self.assertEqual(status,"stalled")
        self.assertEqual(len(actions),5)
    def test_cli_help_no_key_or_display(self):
        env={k:v for k,v in os.environ.items() if k not in {"DISPLAY","GOOGLE_API_KEY","GEMINI_API_KEY"}}
        result=subprocess.run([sys.executable,"agent.py","--help"],env=env,capture_output=True,text=True)
        self.assertEqual(result.returncode,0)
        self.assertIn("--objective",result.stdout)
    def test_cli_objective_recognized(self):
        env={k:v for k,v in os.environ.items() if k not in {"DISPLAY","GOOGLE_API_KEY","GEMINI_API_KEY"}}
        with tempfile.TemporaryDirectory() as runtime:
            env["XDG_RUNTIME_DIR"]=runtime
            result=subprocess.run([sys.executable,"agent.py","--objective","demo","--max-steps","1"],
                                  env=env,capture_output=True,text=True,input="")
        self.assertEqual(result.returncode,1)
        self.assertNotIn("unrecognized arguments",result.stderr)
        self.assertTrue("No API key" in result.stdout or "Missing dependencies" in result.stdout)

if __name__=="__main__":
    unittest.main()

