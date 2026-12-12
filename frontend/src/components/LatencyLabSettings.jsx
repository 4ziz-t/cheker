import { Num, Row } from './SettingRow.jsx';

export default function LatencyLabSettings({ form, set }) {
  return (
    <Row label="Если нет проверки с провода" hint="бан, когда порт недоступен у стольких операторов">
      <Num
        value={form.latencylab_fail_percent}
        onChange={(v) => set('latencylab_fail_percent', v)}
        min={1}
        max={100}
        suffix="%"
      />
    </Row>
  );
}
