import { Num, Row, Segmented } from './SettingRow.jsx';

const MODES = [
  { value: 100, label: 'из всех', title: 'Бан, только если SSH не открывается ни из одной локации в РФ' },
  { value: 50, label: 'из половины', title: 'Бан, если SSH не открывается из половины локаций в РФ и больше' },
  { value: 1, label: 'хотя бы из одной', title: 'Бан, если SSH не открывается хотя бы из одной локации в РФ' },
];

export default function T800Settings({ form, set }) {
  const pct = Number(form.t800_fail_percent);
  const current = pct >= 100 ? 100 : pct >= 50 ? 50 : 1;
  return (
    <>
      <Row label="Проверять все IP каждые" hint="0 — не проверять по расписанию">
        <Num value={form.t800_sweep_minutes} onChange={(v) => set('t800_sweep_minutes', v)} min={0} max={1440} suffix="мин" />
      </Row>
      <Row label="Бан, когда SSH не открывается" wide>
        <Segmented value={current} options={MODES} onChange={(v) => set('t800_fail_percent', v)} />
      </Row>
    </>
  );
}
