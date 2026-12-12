import { Num, Row } from './SettingRow.jsx';

export default function AtlasSettings({ form, set }) {
  return (
    <>
      <Row label="Бан, когда из РФ не открывается" hint="3 точки в РФ; 50% — 2 из 3">
        <Num value={form.atlas_fail_percent} onChange={(v) => set('atlas_fail_percent', v)} min={1} max={100} suffix="%" />
      </Row>
      <Row label="Ждать места в лимите" hint="лимит сервиса — 6 проверок за 10 минут">
        <Num value={form.atlas_max_wait_sec} onChange={(v) => set('atlas_max_wait_sec', v)} min={0} max={3600} suffix="сек" />
      </Row>
    </>
  );
}
