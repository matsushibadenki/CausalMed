import { useState } from 'react';
import type { CohortReview, Locale } from '../lib/types';
import { Info } from './ui';

const text = {
  en: { title: 'Within-study donor pairs', control: 'Control', other: 'Comparison', donor: 'Common donor ID', cells: 'retained cells', draft: 'Unreviewed identity', reviewed: 'Reviewed identity', empty: 'No shared donor IDs', help: 'Pairs use explicit common IDs with retained cells in both arms of the same study and context. Review status covers donor identity in both arms.' },
  ja: { title: '研究内のドナーペア', control: '対照群', other: '比較群', donor: '共通ドナーID', cells: '保持細胞数', draft: '同一性は未確認', reviewed: '同一性を確認済み', empty: '一致する共通ドナーIDはありません', help: '同じ研究・条件の両群に保持細胞があり、明示した共通IDが一致するドナーを表示します。確認状態は両群でのドナー同一性を示します。' },
  zh: { title: '研究内配对供体', control: '对照组', other: '比较组', donor: '共用供体 ID', cells: '保留细胞数', draft: '身份未审核', reviewed: '身份已审核', empty: '没有匹配的共用供体 ID', help: '在同一研究和条件下，两组均有保留细胞且明确填写的共用 ID 相同时计为配对。审核状态表示两组的供体身份是否均已确认。' },
};

function retainedMappings(c: CohortReview) {
  const counts = new Map(c.observation.donors.map(d => [d.label, d.retained]));
  return c.settings.mappings.flatMap(m => {
    const cells = counts.get(m.label) ?? 0;
    return cells > 0 && m.canonicalId ? [{ id: m.canonicalId, reviewed: m.reviewed, cells }] : [];
  });
}

export function PairedDonors({cohorts, locale}: {cohorts: CohortReview[]; locale: Locale}) {
  const [selection, setSelection] = useState('');
  const t = text[locale];
  const arms = cohorts.filter(({settings: s}) => s.partition !== 'exclude' && s.studyId && s.contextId && s.perturbationId);
  const contrasts = arms.filter(c => c.settings.isControl).flatMap(control =>
    arms.filter(c => !c.settings.isControl && c.settings.studyId === control.settings.studyId &&
      c.settings.contextId === control.settings.contextId && c.settings.perturbationId !== control.settings.perturbationId)
      .map(other => ({control, other, key: control.observation.sourceSha256 + '/' + other.observation.sourceSha256})));
  const selected = contrasts.find(c => c.key === selection) ?? contrasts[0];
  if (!selected) return null;

  const optionLabels = contrasts.map(({control, other}) =>
    `${control.settings.studyId} · ${control.settings.contextId} · ${control.settings.perturbationId} ↔ ${other.settings.perturbationId}`);
  const seen = new Set<string>();
  const duplicates = new Set<string>();
  for (const label of optionLabels) {
    if (seen.has(label)) duplicates.add(label);
    seen.add(label);
  }

  const otherDonors = new Map(retainedMappings(selected.other).map(d => [d.id, d]));
  const pairs = retainedMappings(selected.control).flatMap(c => {
    const other = otherDonors.get(c.id);
    return other ? [{ ...c, otherCells: other.cells, reviewed: c.reviewed && other.reviewed }] : [];
  });
  return <section className="paired-donors">
    <header><h3>{t.title} · {pairs.length}</h3><Info text={t.help}/></header>
    <select aria-label={t.title} value={selected.key} onChange={e => setSelection(e.target.value)}>
      {contrasts.map(({key, control, other}, i) => <option key={key} value={key}>
        {optionLabels[i]}{duplicates.has(optionLabels[i]) ? ` (${control.observation.sourceSha256.slice(0,8)} / ${other.observation.sourceSha256.slice(0,8)})` : ''}
      </option>)}
    </select>
    <p>{t.control} · {selected.control.settings.perturbationId}<br/>{t.other} · {selected.other.settings.perturbationId}</p>
    {pairs.length ? <table aria-label={t.title}>
      <thead><tr><th scope="col">{t.donor}</th><th scope="col">{t.control}<br/>{t.cells}</th><th scope="col">{t.other}<br/>{t.cells}</th></tr></thead>
      <tbody>{pairs.map(d => <tr key={d.id}><th scope="row">{d.id}<small>{d.reviewed ? t.reviewed : t.draft}</small></th>
        <td>{d.cells.toLocaleString(locale)}</td><td>{d.otherCells.toLocaleString(locale)}</td></tr>)}</tbody>
    </table> : <p>{t.empty}</p>}
  </section>;
}
