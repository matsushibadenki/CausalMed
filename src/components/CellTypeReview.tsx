import { useState } from 'react';
import { invoke } from '@tauri-apps/api/core';
import { Save } from 'lucide-react';
import { native, refresh, useResearch } from '../lib/bridge';
import { errorMessage } from '../lib/i18n';
import type { CompositionPair, CompositionSide } from '../lib/h5ad';
import type { LabelDecision, LabelReview, Locale } from '../lib/types';
import { Info } from './ui';

import { labelReviewText } from '../lib/labelReviewI18n';

type History = {id:string; name:string};
type SideProps = {locale:Locale; data:CompositionSide; history:History; label:string; choose:(value:string)=>void};

function LabelSide({locale, data, history, label, choose}: SideProps) {
  const t = labelReviewText[locale];
  const index = data.types.indexOf(label);
  const percent = new Intl.NumberFormat(locale, {style:'percent', maximumFractionDigits:1});
  const retained = data.rows.reduce((sum, row) => sum + row.retained, 0);
  const missing = data.rows.reduce((sum, row) => sum + row.missing, 0);
  const coverage = (total:number, unlabelled:number) => total ? percent.format((total-unlabelled)/total) : '—';
  return <div className="label-review-side">
    <label><strong>{history.name}</strong><small>{data.column} · QC {history.id.slice(0,8)}</small>
      <select disabled={!data.types.length} value={label} onChange={e=>choose(e.target.value)}>
        <option value="">{data.types.length ? t.choose : t.noLabels}</option>{data.types.map(type=><option key={type} value={type}>{type}</option>)}
      </select>
    </label>
    <div className="label-coverage">
      <strong>{t.coverage} · {coverage(retained, missing)}</strong>
      {retained > 0 && <meter min={0} max={retained} value={retained-missing} aria-label={t.coverage}/>}
      <small className="coverage-counts">
        <span>{t.annotated} <bdi>{(retained-missing).toLocaleString(locale)} / {retained.toLocaleString(locale)}</bdi></span>
        <span>{t.missing} <bdi>{missing.toLocaleString(locale)}</bdi></span>
      </small>
      {data.missingDonor > 0 && <small>{t.noDonor} {data.missingDonor.toLocaleString(locale)}</small>}
    </div>
    {data.rows.length > 0 && <details><summary>{t.donor} ({data.rows.length})</summary>
      <table><thead><tr><th scope="col">{t.donor}</th><th scope="col">{index >= 0 ? t.share : t.annotated}</th></tr></thead>
        <tbody>{data.rows.map(row=>
          <tr key={row.donor}><th scope="row">{row.donor}<small>{t.coverage} {coverage(row.retained,row.missing)}</small></th>
            <td>{(index >= 0 ? row.counts[index] : row.retained-row.missing).toLocaleString(locale)} / {row.retained.toLocaleString(locale)}
              {index >= 0 && row.retained > 0 && <> ({percent.format(row.counts[index]/row.retained)})</>}</td>
          </tr>)}</tbody>
      </table>
    </details>}
  </div>;
}

type EditorProps = {locale:Locale; projectKey:string; pair:CompositionPair; left:History; right:History; disabled:boolean};

export function CellTypeReview({locale, projectKey, pair, left, right, disabled}: EditorProps) {
  const t = labelReviewText[locale];
  const {document} = useResearch();
  const [a, setA] = useState(''), [b, setB] = useState('');
  const [draft, setDraft] = useState<{decision:LabelDecision|''; evidence:string; revision:number} | null>(null);
  const [error, setError] = useState(''), [saving,setSaving] = useState(false);
  const reviews = (document?.cellTypeReviews ?? []).flatMap(r=>{
    const [first,second] = r.left.qcId === left.id ? [r.left,r.right] : [r.right,r.left];
    return first.qcId === left.id && second.qcId === right.id && first.manifestSha256 === pair.left.manifestSha256 && second.manifestSha256 === pair.right.manifestSha256
      ? [{a:first.label, b:second.label, review:r}] : [];
  });
  const saved = reviews.find(r=>r.a===a && r.b===b)?.review;
  const fields = draft ?? {decision:saved?.decision ?? '', evidence:saved?.evidence ?? '', revision:document?.revision ?? 0};
  const evidenceBytes = new TextEncoder().encode(fields.evidence.trim()).length;
  function select(a:string,b:string) {setA(a); setB(b); setDraft(null); setError('');}
  async function save() {
    if (!draft?.decision || !document || !a || !b) return;
    const review:LabelReview = {left:{qcId:left.id, manifestSha256:pair.left.manifestSha256,label:a},
      right:{qcId:right.id, manifestSha256:pair.right.manifestSha256,label:b},decision:draft.decision,evidence:draft.evidence.trim()};
    setSaving(true); setError('');
    try {
      await invoke('save_cell_type_review',{projectKey,review,expectedRevision:draft.revision});
      await refresh(); setDraft(null);
    } catch(e) {setError(String(e));}
    finally {setSaving(false);}
  }
  return <fieldset className="label-review" disabled={disabled || saving}>
    <legend>{t.title} <Info text={t.help}/></legend>
    <div className="label-review-sides">
      <LabelSide locale={locale} history={left} data={pair.left} label={a} choose={v=>select(v,b)}/>
      <LabelSide locale={locale} history={right} data={pair.right} label={b} choose={v=>select(a,v)}/>
    </div>
    {reviews.length>0 && <details><summary>{t.saved} ({reviews.length})</summary><ul>{reviews.map(r=>
      <li key={JSON.stringify([r.a,r.b])}><button type="button" className="button" onClick={()=>select(r.a,r.b)}>{r.a} ↔ {r.b} · {t[r.review.decision]}</button></li>)}</ul></details>}
    {a && b && <><label>{t.decision}
      <select value={fields.decision} onChange={e=>setDraft({...fields, decision:e.target.value as LabelDecision})}>
        <option value="">{t.none}</option>{(['equivalent','distinct','uncertain'] as const).map(d=><option key={d} value={d}>{t[d]}</option>)}
      </select></label>
      <label>{t.evidence}<textarea rows={2} value={fields.evidence} onChange={e=>setDraft({...fields,evidence:e.target.value})}/></label>
      {evidenceBytes > 1200 && <small role="alert">{t.invalid_label_review}</small>}
      <div><button type="button" className="button" onClick={()=>void save()} disabled={!native || !draft?.decision || !fields.evidence.trim() || evidenceBytes>1200}><Save size={15}/>{t.save}</button>
      {draft && <button type="button" className="button" onClick={()=>{void refresh();setDraft(null);setError('');}}>{t.reset}</button>}
      {saved && !draft && <small role="status">{t.saved}</small>}</div>
      {error && <p role="alert">{error==='invalid_label_review'||error==='review_limit'?t[error]:errorMessage(error,locale,'evaluation')}</p>}
    </>}
  </fieldset>;
}
