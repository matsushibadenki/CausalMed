import { useState } from 'react';
import type { DonorComposition } from '../lib/h5ad';
import type { Locale } from '../lib/types';
import { qcText } from '../lib/qcI18n';
import { Info } from './ui';

export function CellTypeComposition({data, column, locale, sampleWide = data.status === 'sample'}: {data: DonorComposition; column: string; locale: Locale; sampleWide?: boolean}) {
  const [selected, setSelected] = useState('');
  const t = qcText[locale];
  const donorRow = data.status === 'complete' ? data.rows.find(r => r.donor === selected) ?? data.rows[0] : undefined;
  const row = data.status === 'sample' ? data : donorRow;
  const counts = (data.status === 'complete' || data.status === 'sample') && row
    ? data.types.map((label, i) => ({label, cells: row.counts[i], missing: false})).sort((a,b) => b.cells - a.cells) : [];
  if (row?.missing) counts.push({label: t.missingType, cells: row.missing, missing: true});
  const format = new Intl.NumberFormat(locale, {style: 'percent', maximumFractionDigits: 1});

  const visible = data.status === 'sample' ? counts.filter((item, i) => i < 6 || item.missing) : counts;
  const remaining = data.status === 'sample' ? counts.slice(6).filter(item => !item.missing) : [];
  const bars = (items: typeof counts) => row && row.retained > 0 && <ul>{items.map(({label, cells, missing}) =>
    <li key={missing ? 'missing' : 'type-' + label}><span>{label.split(/(?<=[._/-])/).map((part, i) => <span key={i}>{i > 0 && <wbr/>}{part}</span>)}</span>
      <span className="composition-track" aria-hidden="true"><i style={{width: (100*cells/row.retained)+'%'}}/></span>
      <span>{cells.toLocaleString(locale)} · {format.format(cells/row.retained)}</span>
    </li>)}</ul>;

  return <section className="qc-composition">
    <header><h4>{sampleWide ? t.sampleComposition : t.composition}</h4><code>{column}</code><Info text={sampleWide ? t.sampleHelp : t.compositionHelp}/></header>
    {data.status === 'complete' || data.status === 'sample' ? <>
      {data.status === 'complete' && data.missingDonor > 0 && <p>{t.after} · {t.missing} {data.missingDonor.toLocaleString(locale)}</p>}
      {row && row.retained > 0 ? <>{data.status === 'complete' && donorRow && <label>{t.chooseDonor}
        <select value={donorRow.donor} onChange={e => setSelected(e.target.value)}>
          {data.rows.map(r => <option key={r.donor}>{r.donor}</option>)}
        </select>
      </label>}
      <p>{t.retained} · {row.retained.toLocaleString(locale)} {t.cells}</p>
      {bars(visible)}
      {remaining.length > 0 && <details><summary>{t.otherLabels} ({remaining.length})</summary>{bars(remaining)}</details>}</> : <p>{data.status === 'sample' ? t.noSampleCells : t.noDonorCells}</p>}
    </> : <p>{data.status === 'donor_limit' ? t.donorLimit : t.typeLimit}</p>}
  </section>;
}
