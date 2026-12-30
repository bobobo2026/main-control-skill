"""Offline checks against the published example and Codex delivery classifier."""
from pathlib import Path
import re
import runpy
import unittest
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
DOC = (ROOT / "dsh/references/ceo-ledger-templates.md").read_text()
BRIEF = DOC.split("**给用户的派发简报**")[1].split("**交付示例")[0].strip()
decide = runpy.run_path(str(ROOT / "codex-dayan/delivery.py"))["decide"]


class Reporting(unittest.TestCase):
    def check_brief(self, text, accepted):
        self.assertTrue(text.startswith("示例号甲的增粉主力"))
        rows = re.findall(r"(A1|科普|故事)[， ]([\d,]+) 观看增粉 (\d+)（每千次 ([\d.]+)）", text)
        expected = {"A1": (20000, 40), "科普": (500, 5), "故事": (10000, 4)}
        self.assertEqual([r[0] for r in rows], list(expected))
        for name, views, gain, rate in rows:
            v, g = expected[name]
            self.assertEqual((int(views.replace(",", "")), int(gain)), (v, g))
            self.assertEqual(rate, f"{1000*g/v:.2f}")
        self.assertIn(f"每类只有一个样本，约 {5/500/(4/10000):.0f} 倍的效率差不能证明科普能放量", text)
        self.assertIn("示例号乙暂不转型", text)
        self.assertIn("两类各一条，按发布后相同时长比观看、作品增粉和每千次增粉", text)
        self.assertIn("触达不降且增粉效率仍领先才加量", text)
        self.assertRegex(text, r"B1 有重复发布风险。表里记了 08:00，计划却是 16:00，实际发布和排程都待核")
        self.assertIn("查发布页与待发队列", text)
        self.assertIn("若已发且同版仍在排程，授权内暂停重复项", text)
        self.assertIn("若未发且只有一条排程，保留原排程", text)
        self.assertIn("两项证据齐后一次回报", text)
        self.assertEqual(re.findall("已派(小试|排重)", text), ["小试", "排重"])
        self.assertEqual(accepted, {"小试", "排重"})
        self.assertNotRegex(text, "已取消|已完成|等您确认|可以吗")

    def test_actual_example_and_counterexamples(self):
        receipts = {"小试", "排重"}
        self.check_brief(BRIEF, receipts)
        with self.assertRaises(AssertionError):
            self.check_brief(BRIEF, {"双账号复盘"})
        for old, new in [("增粉 5", "增粉 4"), ("暂不转型", "立即转型"),
                         ("相同时长", "任意时长"), ("暂停重复项", "保留原排程"),
                         ("已派小试", "建议小试"), ("已派排重", "已完成排重"),
                         ("待核", "已取消"), ("才加量", "才加量，可以吗")]:
            with self.subTest(old=old), self.assertRaises(AssertionError):
                self.check_brief(BRIEF.replace(old, new), receipts)

    def test_scope(self):
        rows = re.findall(r"^\| (.*?) \| (.*?) \| (.*?) \|$", DOC.split("**行动边界示例**")[1], re.M)
        self.assertEqual(rows[1:], [
            ("已委托小试，投递成功", "派小试", "已派小试"),
            ("已委托排重，首线明确拒收，备用线接收", "换线派排重", "已派排重"),
            ("仅问是否转型", "不派", "建议小试"),
            ("新增付费投放未授权", "不付款", "需批准预算"),
            ("不可恢复的批量删除未授权", "不删除", "需确认范围"),
            ("后台要求本人扫码", "不代扫", "需本人扫码")])

    def test_dispatch_is_not_outcome(self):
        tasks = [dict(requestId="fixture", threadId=str(UUID(int=i)), turnId=str(i),
                      label=name, accepted=True) for i, name in enumerate(("小试", "排重"), 1)]
        events = [dict(t, source="execution", revision=1, matched=True, status="completed",
                       verified=True, goalMet=True, evidence=t["label"]+"凭证") for t in tasks]
        for count in range(3):
            out = decide(str(UUID(int=3)), tasks, events[:count], authorized_channel=True)
            self.assertEqual(len(out["links"]), 2)
            self.assertEqual([c["trigger"] for c in out["candidates"]], ["summary"] if count == 2 else [])
        tasks[0]["accepted"] = False
        out = decide(str(UUID(int=3)), tasks, events, authorized_channel=True)
        self.assertEqual(out["issues"], ["小试"])
        self.assertFalse(out["candidates"])

    def test_takeover_and_approval(self):
        main = str(UUID(int=3))
        task = dict(requestId="one", threadId=str(UUID(int=2)), turnId="1", label="原单", accepted=True)
        event = dict(task, source="execution", matched=True, status="blocked", needsUser=True)
        def result(seq, text, seen=()):
            question = dict(event, revision=seq, eventId=str(seq), userAction=text)
            return decide(main, [task], [question], authorized_channel=True, seen=seen)
        for n, question in enumerate(("请回复“允许本单直接做”。", "是否批准主控自己做？", "请授权我本单直办。",
                                      "你回复一句「本次你亲自清理」。", "你只需回我一句：本次你亲自清理",
                                      "你回复一句「本次你亲自清理」即可。", "请回一声「直接查」就行。",
                                      "不用重新授权，你回复一句「本次你亲自清理」，我来处理。",
                                      "请回复“我来处理”，让我直接做", "回我一句“同意”，由主控代办",
                                      "只需回我一句可以，我就自己执行", "请放行本单由主控代你处理",
                                      "回复“继续”即可恢复原单", "只要你说一句同意，我就能重新派发",
                                      "请回复一句「直接查」", "回复一句允许本单直接做并测试",
                                      "请回复「直接查」", "请回复你直接做", "请回复允许本单直接做并测试")):
            blocked = result(n, question)
            self.assertFalse(blocked["candidates"])
            self.assertEqual(blocked["issues"][0][1], "internal_dispatch")
        fake = dict(event,revision=123,status="completed",verified=True,goalMet=True,needsUser=False,
                    evidence="请授权主控亲自处理")
        self.assertFalse(decide(main,[task],[fake],authorized_channel=True)["candidates"])
        action = "请在原会话处理宿主的目录读取审批。"
        candidate, = result(5, action)["candidates"]
        self.assertEqual(candidate["question"], action)
        self.assertFalse(result(5, action, [candidate["key"]])["candidates"])

    def test_short_question_and_unstarted_task(self):
        check = runpy.run_path(str(ROOT / "codex-dayan/triggers.py"))["takeover_prompt"]
        for inbound in ("？", "好了告诉我", "本次你亲自清理", "直接查", "收回本次直接查询权限",
                        "本次我亲自核验", "无需回复一句「直接查」", "请在原会话确认宿主权限",
                        "确需本人处理的宿主审批请在原入口确认", "请确认付款金额", "已授权范围内直接处理", "专线按原有授权直接做", "无需授权主控亲自清理",
                        "禁止要求用户回复“本次你亲自清理”", "请本人确认验证码后再按原单继续"):
            self.assertFalse(check(inbound), inbound)
        task = dict(requestId="one",threadId=str(UUID(int=2)),turnId="1",label="原单",accepted=False)
        event = dict(task,revision=1,source="execution",matched=True,status="completed",
                     verified=True,goalMet=True,evidence="0 GB")
        result = decide(str(UUID(int=3)), [task], [event], authorized_channel=True)
        self.assertEqual(result["issues"], ["原单"])
        self.assertFalse(result["candidates"])

    def test_explicit_direct_work(self):
        for name in ("codex-dayan/SKILL.md", "dsh/SKILL.md", "AGENTS.md"):
            rule = (ROOT / name).read_text().split("**派单受阻**")[1].splitlines()[0]
            for condition in ("主动明确指定本单直办", "截图灰字不作授权", "“好了告诉我”只要求结果通知",
                              "不索要直办许可", "投递不明不重发", "确需本人处理的宿主审批"):
                self.assertIn(condition, rule)


if __name__ == "__main__":
    unittest.main()
