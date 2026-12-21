"""Offline checks for ambiguous publications, requested outputs and overrides."""
import pytest

from scitrace_langchain.routing import route


@pytest.mark.parametrize("question", [
    "请调研近五年的多模态学习方法。",
    "针对可穿戴设备开展调研，梳理实验协议。",
    "基于这些论文撰写完整综述，按章节输出。",
    "跨论文分析实验方法和数据集，输出一篇两千字的报告。",
    "有关强化学习的综述，分章节讨论实现和评测。",
    "给我一篇关于在线学习的完整综述。",
    "Prepare a 2,500-word survey comparing three studies.",
    "A 1500 word survey on battery chemistry.",
    "Please give me a comprehensive survey.",
    "Review the literature on data provenance.",
    "Write a report on the limitations of this systematic review.",
])
def test_research_deliverable(question):
    d = route(question)
    assert (d["mode"], d["task_type"]) == ("team", "research")
    assert d["signals"]["report_intent"] == "create"
    assert d["router_model_calls"] == 0 and "strategy" not in d


@pytest.mark.parametrize("question", [
    "这篇研究报告的作者是谁？",
    "这篇文献综述发表于哪一年？",
    "系统综述的样本量是多少？",
    "谁撰写了这份调研报告？",
    "这篇综述纳入了几篇研究？",
    "不用写研究报告，请给出作者姓名。",
    "请输出这份研究报告中的作者名单。",
    "研究报告用的什么数据集？",
    "请给出该调研报告的 DOI。",
    "Who wrote this research report?",
    "Please provide the author of this research report.",
    "When was the literature review published?",
    "How many studies are included in this systematic review?",
])
def test_existing_publication_fact(question):
    d = route(question)
    assert (d["mode"], d["task_type"]) == ("model", "qa")
    assert d["signals"]["report_intent"] == "reference"
    assert not d["signals"]["synthesis"]


@pytest.mark.parametrize("question,mode,kind,strategy", [
    ("比较两份研究报告的作者和发表年份", "team", "qa", "parallel_readers"),
    ("Compare two systematic reviews.", "team", "qa", "parallel_readers"),
    ("这篇综述的样本量是多少？作者是谁？", "agent", "qa", None),
    ("请结合最近的论文分析研究空白", "team", "research", None),
    ("设计报告生成服务的部署方案", "team", "implementation", None),
    ("总结所有文档", "team", "qa", None),
    ("如何撰写文献综述？", "model", "qa", None),
    ("How do I write a report?", "model", "qa", None),
    ("Write a 200-word introduction.", "model", "qa", None),
    ("分别查阅《城市年报》和《地区统计简报》，核对人口增量。", "team", "qa", "parallel_readers"),
    ("核对第 2 版与第 3 版手册支持的接口类型。", "team", "qa", "parallel_readers"),
    ("从 A 和 B 各自的论文中列出训练时长。", "team", "qa", "parallel_readers"),
    ("请核对这篇论文中的作者、经费和出版日期。", "agent", "qa", None),
    ("比较同一篇论文里两种模型的准确率。", "agent", "qa", None),
    ("请从上传的电力负荷调研报告中确认，实验用的是什么仪表？", "model", "qa", None),
    ("这篇学术论文的试验在哪开展，观察期有多久？", "agent", "qa", None),
    ("What was the sampling rate, and were noisy channels removed?", "agent", "qa", None),
    ("附件里有五篇关于水能利用的文章，每篇给一个发电量数字。", "team", "qa", "parallel_readers"),
    ("请把文献调研的全文写出来，控制在 3000 字。", "team", "research", None),
])
def test_other_routing_paths(question, mode, kind, strategy):
    d = route(question)
    assert (d["mode"], d["task_type"], d.get("strategy")) == (mode, kind, strategy)


@pytest.mark.parametrize("task_type", ["research", "implementation", "article_review", "evidence_matrix"])
def test_explicit_task_takes_precedence(task_type):
    d = route("Who is the author of this systematic review?", task_type)
    assert (d["mode"], d["task_type"]) == ("team", task_type)
