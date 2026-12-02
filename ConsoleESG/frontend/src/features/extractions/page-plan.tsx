import { useState } from "react";
import { pdfUrl, RequestError, segment } from "../../shared/api";
import type { ClausePagePlan } from "../../shared/contracts";
import { useResource } from "../../shared/resource";
import { Loading, ReadError } from "../../shared/ui";

const decisions = { selected: "已入选", page_limit: "超出页数预算", outside_shortlist: "未进入候选" };
const bases: Record<ClausePagePlan["pages"][number]["basis"], string> = {
  printed_annual_row: "印刷年度行", printed_label: "数值行的完整印刷名称", phrase: "原文短语", word_group: "页内词项匹配",
  vocabulary: "扩展词", vocabulary_value_row: "同一数值行命中扩展词", none: "无文字命中",
};
const routes: Record<string, string> = {
  lexical: "文字匹配", fallback: "备用页", adjacent: "相邻页", weak_text: "文字稀少", hint: "页提示", shared_table: "同页表格",
};

function RankedPages({ runId, clauseKey, assetId }: { runId: string; clauseKey: string; assetId?: string }) {
  const plan = useResource<ClausePagePlan>("extraction", `/api/runs/${segment(runId)}/page-plan/${segment(clauseKey)}`);
  const [filter, setFilter] = useState("");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  if (plan.error instanceof RequestError && plan.error.status === 404)
    return <p>这次运行尚无已记录的找页明细。 <button className="button-secondary" onClick={plan.reload}>刷新</button></p>;
  if (plan.error) return <ReadError error={plan.error} retry={plan.reload}/>;
  if (!plan.data) return <Loading/>;
  const pages = plan.data.pages.filter(row =>
    (!filter || row.decision === filter) && (!query || row.page_index + 1 === Number(query))
  ).sort((a, b) => (a.rank ?? Infinity) - (b.rank ?? Infinity) || a.page_index - b.page_index);
  const size = 25;
  return <>
    <div className="result-filters"><span>页数预算 {plan.data.page_limit}</span>
      <select aria-label="找页结果" value={filter} onChange={event => { setFilter(event.target.value); setOffset(0); }}>
        <option value="">所有页</option>{Object.entries(decisions).map(([value, title]) => <option key={value} value={value}>{title}</option>)}
      </select>
      <input aria-label="查 PDF 页码" type="number" min={1} placeholder="查 PDF 页码" value={query}
        onChange={event => { setQuery(event.target.value); setOffset(0); }}/>
    </div>
    <div className="table-scroll"><table className="data-table"><thead><tr><th>PDF 页</th><th>候选顺位</th><th>结果</th><th>定位依据</th><th>命中内容</th></tr></thead>
      <tbody>{pages.slice(offset, offset + size).map(row =>
        <tr key={row.page_index}><td>{assetId ? <a target="_blank" rel="noreferrer" href={pdfUrl(assetId, row.page_index + 1)}>{row.page_index + 1}</a> : row.page_index + 1}</td>
          <td>{row.rank ?? "—"}{row.lexical_rank != null && <small>文字匹配第 {row.lexical_rank} 位</small>}</td>
          <td>{decisions[row.decision]}</td>
          <td>{[bases[row.basis], row.exact_label && row.basis === "phrase" && "命中条款精确标签",
              ...row.routes.map(route => routes[route])].filter(Boolean).join(" · ")}
            <small>{[`文字得分 ${row.score}`, row.numeric_table && "页含数值表特征",
              row.matched_clause_count > 0 && `本页命中 ${row.matched_clause_count} 个条款`].filter(Boolean).join(" · ")}</small></td>
          <td>{row.terms.join("、") || "—"}</td>
        </tr>)}</tbody></table></div>
    <div className="result-footer"><span>{pages.length ? `第 ${offset + 1}–${Math.min(offset + size, pages.length)} 条，共 ${pages.length} 条` : "本次筛选没有页面"}</span>
      {pages.length > size && <div><button className="button-secondary" disabled={!offset} onClick={() => setOffset(offset-size)}>上一页</button>
        <button className="button-secondary" disabled={offset + size >= pages.length} onClick={() => setOffset(offset+size)}>下一页</button></div>}
    </div>
  </>;
}

export function ClausePageSelection(props: { runId: string; clauseKey: string; assetId?: string }) {
  const [open, setOpen] = useState(false);
  return <details onToggle={event => setOpen(event.currentTarget.open)}><summary>查看原页入选与排除依据</summary>
    {open && <RankedPages {...props}/>}
  </details>;
}
