import {cleanup, fireEvent, render, screen} from '@testing-library/react';
import {afterEach, expect, it, vi} from 'vitest';
import {FactEvidence, type OrganizedTable} from './results';
import type {SourceFact} from '../../shared/contracts';
import {ClauseResultPage} from './result-pages';
import {ClausePageSelection} from './page-plan';
import {invalidate} from '../../shared/resource';

type Table = Parameters<typeof OrganizedTable>[0]['table'];
function fixture(count = 4): Table {
  const cell = (value: string) => ({state:'available', value, raw_text:value, evidence:[]});
  return {data_kind:'quantitative', clause_key:'TEST', definition:{fields:[
    {key:'label',label:'项目',role:'source_label',binding:{source:'fact',key:'source_row_label'}},
    {key:'raw',label:'原值',role:'raw_value',binding:{source:'value',key:'value_raw'}},
    {key:'unit',label:'原单位',role:'unit',binding:{source:'value',key:'unit_raw'}},
    {key:'period',label:'期间',role:'reported_identity',binding:{source:'identity',key:'reporting_period'}},
  ]}, rows:Array.from({length:count},(_,i)=>({row_id:'r'+i,source_fact_id:'f'+i,
    result_class:count>4 || i<2 ? 'target':i===2?'other':'unresolved',
    cells:{label:cell('项目'+i),raw:cell(i===0?'0':'1,530.14'),unit:cell(i%2?'kg':'吨'),period:cell(i%2?'2024':'2025')}}))} as unknown as Table;
}
function loadResults(table: Table) {
  const rows = table.rows || [];
  const periodLabel = (value: unknown) => typeof value === 'string' ? value : '2025 Q2';
  const fetchPage = vi.fn(async (url: string) => {
    const { searchParams: params } = new URL(url, 'http://localhost');
    const period = params.get('period');
    const unit = params.get('unit');
    const relation = params.get('relation');
    const relationByClass = {target: 'match', other: 'different', unresolved: 'uncertain'};
    const selected = rows.filter(row =>
      (!relation || relationByClass[row.result_class as keyof typeof relationByClass] === relation) &&
      (!period || periodLabel(row.cells.period.value) === period) &&
      (!unit || row.cells.unit.value === unit));
    const offset = Number(params.get('cursor') || 0);
    const size = Number(params.get('limit'));
    const items = selected.slice(offset, offset + size);
    return new Response(JSON.stringify({
      table: {...table, rows: items}, facts: [], total: selected.length, returned: items.length,
      next_cursor: offset + size < selected.length ? String(offset + size) : null,
      periods: [...new Set(rows.map(row => periodLabel(row.cells.period.value)))],
      units: [...new Set(rows.map(row => row.cells.unit.value))],
      relations: {match: rows.filter(row => row.result_class === 'target').length, different: 1, uncertain: 1},
    }));
  });
  vi.stubGlobal('fetch', fetchPage);
  render(<ClauseResultPage sessionId="session" clauseKey="TEST" active={false}/>);
  return fetchPage;
}

afterEach(() => {
  cleanup();
  invalidate();
  vi.unstubAllGlobals();
});

it('keeps the raw zero and requests the selected relation, period, and unit', async () => {
  const requests = loadResults(fixture());
  expect(await screen.findByText('0')).toBeTruthy();
  expect(screen.queryByText('项目2')).toBeNull();
  const period = screen.getByLabelText<HTMLSelectElement>('期间筛选');
  fireEvent.change(period, {target: {value: '2025'}});
  expect(period.value).toBe('2025');
  await screen.findByText('共 1 条 · 本页 1 条');
  expect(screen.queryByText('项目1')).toBeNull();
  fireEvent.click(screen.getByRole('button', {name: /其他数据/}));
  expect(await screen.findByText('项目2')).toBeTruthy();
  expect(screen.queryByText('项目0')).toBeNull();
  fireEvent.change(screen.getByLabelText('单位筛选'), {target: {value: 'kg'}});
  expect(await screen.findByText('此分类暂无数据')).toBeTruthy();
  expect(requests.mock.lastCall?.[0]).toContain('relation=different&period=2025&unit=kg');
});

it('uses the returned cursor to read the remaining rows', async () => {
  const requests = loadResults(fixture(55));
  expect(await screen.findByText('项目49')).toBeTruthy();
  expect(screen.queryByText('项目50')).toBeNull();
  fireEvent.click(screen.getByRole('checkbox', {name: '原单位'}));
  expect(screen.queryByRole('columnheader', {name: '原单位'})).toBeNull();
  fireEvent.click(screen.getByRole('button', {name: '下一页'}));
  expect(await screen.findByText('项目54')).toBeTruthy();
  expect(screen.queryByRole('columnheader', {name: '原单位'})).toBeNull();
  expect(screen.queryByText('项目49')).toBeNull();
  expect(screen.getByText('共 55 条 · 本页 5 条')).toBeTruthy();
  expect(requests.mock.lastCall?.[0]).toContain('cursor=50');
});

it('shows all years by default and requests the displayed quarter as a filter', async () => {
  const table = fixture(3);
  table.rows!.forEach((row, i) => {
    row.result_class = 'target';
    row.cells.period.value = i === 2 ? {kind: 'quarter', year: 2025, quarter: 2, raw: '2025年第二季度'} : String(2023 + i);
  });
  const requests = loadResults(table);
  expect(await screen.findByText('项目2')).toBeTruthy();
  expect(screen.getByText('项目0')).toBeTruthy();
  expect(screen.getByText('项目1')).toBeTruthy();
  fireEvent.change(screen.getByLabelText('期间筛选'), {target: {value: '2025 Q2'}});
  await screen.findByText('共 1 条 · 本页 1 条');
  expect(screen.getByText('项目2')).toBeTruthy();
  expect(screen.queryByText('项目0')).toBeNull();
  expect(requests.mock.lastCall?.[0]).toContain('period=2025+Q2');
});

it('opens the corresponding original page while preserving printed fields and category codes', () => {
  const fact = {
    source_row_label: '2 类间接排放',
    report_resource: {asset_id: 'pdf-test'},
    value: {kind:'quantitative', value_raw:'2,541,120', unit_raw:'tCO₂e'},
    identity: {measurement_method: {state:'stated', raw_text:'Location based', value:'location_based'},
      reporting_period: {state:'stated', raw_text:'2024 年', value:{kind:'annual',year:2024}}},
    evidence: [{page_index:41, excerpt:'2,541,120', role:'value'}, {page_index:42, excerpt:'Location based', role:'row'}],
  } as SourceFact;
  render(<FactEvidence fact={fact} onClose={() => {}}/>);
  expect(screen.getByRole('dialog', {name:'核对报告原页'})).toBeTruthy();
  expect(screen.getByText('tCO₂e')).toBeTruthy();
  expect(screen.getByText('2024 年')).toBeTruthy();
  expect(screen.getByText('Location based', {selector: 'span'})).toBeTruthy();
  expect(screen.getByText('记录值 location_based')).toBeTruthy();
  expect(screen.getByAltText('报告原页，第 42 页').getAttribute('src')).toContain('/reading-pages/41/image');
  fireEvent.change(screen.getByRole('combobox', {name:'报告原页'}), {target:{value:'42'}});
  const preview = screen.getByAltText('报告原页，第 43 页');
  expect(preview.getAttribute('src')).toContain('/reading-pages/42/image');
  fireEvent.error(preview);
  expect(screen.getByRole('status').textContent).toContain('原页预览暂不可用');
  expect(screen.getByRole('region', {name:'报告原页'}).querySelector('a')?.getAttribute('href')).toContain('/file#page=43');
});

it('opens the frozen page plan on demand and links an excluded page back to its PDF', async () => {
  const fixture = {clause_key: 'WATER', contract_digest: 'test', page_limit: 1, pages: [
    {page_index: 10, rank: 1, lexical_rank: 1, decision: 'selected', basis: 'printed_label', terms: ['Water consumption'],
      routes: ['lexical'], score: 3, annual_row: false, exact_label: true, numeric_table: true, matched_clause_count: 2},
    {page_index: 16, rank: 2, lexical_rank: 2, decision: 'page_limit', basis: 'vocabulary_value_row', terms: ['consumption'],
      routes: ['lexical'], score: 1.25, annual_row: false, exact_label: false, numeric_table: false, matched_clause_count: 0},
  ]};
  const fetchPage = vi.fn(async (_url: RequestInfo | URL) => new Response(JSON.stringify(fixture)));
  vi.stubGlobal('fetch', fetchPage);
  render(<ClausePageSelection runId="plan-check" clauseKey="WATER" assetId="pdf-test"/>);
  expect(fetchPage).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('查看原页入选与排除依据'));
  await screen.findByText('consumption');
  expect(screen.getByText(/数值行的完整印刷名称/)).toBeDefined();
  expect(screen.getByText(/文字得分 3/).textContent).toContain('本页命中 2 个条款');
  expect(String(fetchPage.mock.calls[0]?.[0])).toContain('/extraction/api/runs/plan-check/page-plan/WATER');
  fireEvent.change(screen.getByRole('combobox', {name: '找页结果'}), {target: {value: 'page_limit'}});
  expect(screen.queryByRole('link', {name: '11'})).toBeNull();
  expect(screen.getByRole('link', {name: '17'}).getAttribute('href')).toContain('page=17');
});
