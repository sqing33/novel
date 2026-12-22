# 验证证据说明

本目录是 2026-12-20 墨卷 main 新流程全文实测的核对材料（只读）。

| 文件 | 内容 |
| --- | --- |
| 01-基线状态.json | 起点（旧流程终点）快照：final 66 / stale 333 / draft 1，words 1,000,113，cost 128.638848，limit 200，issues 1（第67章） |
| 02-400章定稿状态.json | 400 章全部 final 时的状态：complete false、audit_cursor 0、issues 189、cost 244.994228、revision 6703、words 938,482 |
| 03-final_checks问题汇总.json | 189 条 final_checks 问题按 kind 汇总（伏笔未回收 186 / 重复桥段 2 / 总字数 1）与样本、受影响章数 162 |
| 04-小范围验证-stale级联.json | 副本上对 final 第2章 manuscript.save：before {draft1,final66,stale333} → after {draft2,final1,stale397}；draft 章不触发 |
| 05-按章介入统计.json | 400 章分类：首轮通过 169、仅内部自动修订 109、需 action=repair 122、会话手改 0 |
| 06-关键事件摘录-400final-finalchecks.txt | driver_new.log 第 4583–4596 行原样摘录：400final → final_checks 189 → repair 空转「当前没有待自动修订的章节」 |
| 07-代码位置证据.md | 根因/卡点的代码行号与依据（manuscript.save 级联、serial.final_checks/ write_book failed 查询） |
| 08-预算与用量.json | 基线→400final 的 input/output/cost、limit 200→500、余量 |

过程文件（_work）：
- driver_new.log（全量驱动日志）、driver_new_state.json（驱动状态）
- state_at_400final.sqlite（400 final 快照库，408,813,568 字节）
- snapshot.py、driver_new.py、smalltest_test.py、smalltest_result.json、chapter_intervention_stats.json、baseline.json
- 服务与代码：run_server.py
