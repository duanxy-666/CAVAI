# 回归测试：容量直接来自模型档案；工具分页没有隐藏固定字节上限。
import unittest
from agent.model_capabilities import planning
from agent.tools import page

class SourceBackedLimitsTests(unittest.TestCase):
    def test_output_limit_comes_from_model_profile(self):
        profile={"id":"fixture","context":200000,"output":90000,"input":None}
        cfg={"_profile":profile,"model":"fixture"}
        window,out,available,origin=planning(cfg)
        self.assertEqual((window,out,available),(200000,90000,110000))
        self.assertEqual(origin,"models_dev_planning_assumption")

    def test_user_output_limit_is_respected(self):
        profile={"id":"fixture","context":200000,"output":90000,"input":None}
        cfg={"_profile":profile,"model":"fixture","max_output_tokens":120000}
        self.assertEqual(planning(cfg)[:3],(200000,120000,80000))

    def test_no_implicit_page_byte_cap(self):
        value={"x":"a"*30000}
        self.assertTrue(page(value)["complete"])
        self.assertEqual(page(value)["value"],value)
        self.assertFalse(page(value,0,20,1000)["complete"])

if __name__=="__main__":unittest.main()
