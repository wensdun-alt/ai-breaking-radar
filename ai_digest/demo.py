"""Clearly fictional data for offline pipeline and layout verification."""
from datetime import timedelta

from .models import Article, Item, Report
from .network import fingerprint


def demo_report(start, end):
    facts = [
        "【虚构样例】示例芯片公司公布一款用于演示的推理加速卡，并在公告中描述其目标工作负载及测试环境。该公告只用于验证日报格式，文中的产品、公司和性能均不代表真实市场动态，也未经过任何独立测试。",
        "【虚构样例】示例研究团队发布一份用于演示的模型说明，介绍开放权重及评测方式。该材料仅用于测试本地摘要、归档和来源链接的展示流程，所有研究实体及发布内容均为虚构，不应作为技术决策或商业判断的依据。",
        "【虚构样例】示例数据平台公布一份用于演示的合成数据说明，列出数据来源标记和质量检查步骤。相关平台、数据集与发布日期均为测试占位内容，不对应实际新闻，也不能据此推断任何数据产品的效果或授权范围。",
        "【虚构样例】示例应用团队展示一套用于演示的企业智能体流程，包含人工确认及任务记录功能。该展示仅用于验证日报在移动端的阅读效果，客户、产品和业务指标均未真实发生，不能视作已经落地的商业案例。",
        "【虚构样例】示例公司公布一份用于演示的合作计划，描述其拟开展的技术试验与后续评估步骤。该合作及参与企业均为虚构，相关信息仅用于测试日报的公司栏目，不意味着存在实际签约、收入或战略调整。",
    ]
    categories = ["算力", "算法", "数据", "应用", "公司"]
    articles, items = {}, []
    for index, (fact, category) in enumerate(zip(facts, categories)):
        aid = fingerprint(f"demo-{index}")
        analysis = "这条样例用于检查事实与分析的区分。真实运行时，应继续核对原始证据及适用条件。"
        item = Item(article_id=aid, category=category, importance=4,
                    event_key=f"demo-event-{index}", fact=fact, analysis=analysis,
                    evidence_quote=fact[:40])
        articles[aid] = Article(id=aid, title=f"虚构演示：{category}动态样例",
                               url=f"https://example.com/demo/{index}", source="虚构样例来源",
                               tier=1, categories=[category], published_at=end - timedelta(hours=index + 1),
                               fetched_at=end, evidence=fact, fingerprint=fingerprint(fact))
        items.append(item)
    observation = ("这是一份完全虚构的离线演示日报，用于验证五个方向的展示、中文段落长度、来源链接、移动端排版和历史文件生成。"
                   "它不描述任何真实发生的人工智能新闻，也不对技术进步或市场变化作出判断。正式运行时，系统会先采集具有明确发布日期的材料，"
                   "再结合历史记录筛选重要事件；来源不足时会明确提示信息获取不完整。")
    return Report(date=end.date().isoformat(), start=start, end=end, items=items, articles=articles,
                  observation=observation, business="若真实材料能持续支持某项机会，可先开展小范围验证，再根据成本与效果决定是否投入。", demo=True)
