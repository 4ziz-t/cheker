import { useEffect, useState } from 'react';
import { settingsApi } from '../api/index.js';
import BschekOperatorPicker, { countCovered } from './BschekOperatorPicker.jsx';
import { Num, Row } from './SettingRow.jsx';
import Spinner from './Spinner.jsx';

export default function BschekSettings({ form, set }) {
  const [units, setUnits] = useState(null);
  const [error, setError] = useState('');
  const [text, setText] = useState('');
  const selected = form.bschek_units || [];

  useEffect(() => {
    settingsApi
      .bschekUnits()
      .then(setUnits)
      .catch((e) => setError(e.message));
  }, []);

  useEffect(() => {
    setText(selected.join(', '));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [form.bschek_units]);

  const applyText = () =>
    set(
      'bschek_units',
      [
        ...new Set(
          text
            .split(/[,\s]+/)
            .map((s) => s.trim())
            .filter(Boolean),
        ),
      ],
    );

  return (
    <>
      <div className="srow srow--block">
        <div className="srow__text">
          <span className="srow__label">Операторы для автопроверок</span>
          <span className="srow__hint">
            Каждый округ — отдельное списание. Под выбор подходит единиц: <b>{countCovered(units, selected)}</b>
            {!selected.length && ' — ничего не выбрано, проверка не пойдёт'}
          </span>
        </div>
        {error && <span className="srow__hint text-warn">Список операторов недоступен: {error}</span>}
        {!units && !error && <Spinner size={16} />}
        {units && <BschekOperatorPicker units={units} value={selected} onChange={(v) => set('bschek_units', v)} />}
        <details className="bs-advanced">
          <summary>Точная настройка (оператор|округ|БС)</summary>
          <input
            className="input mono"
            value={text}
            onChange={(e) => setText(e.target.value)}
            onBlur={applyText}
            placeholder="mts|*|off, beeline|цфо|on"
            spellCheck={false}
          />
        </details>
      </div>
      <Row label="Бан, если порт недоступен у" hint="доля выбранных единиц">
        <Num value={form.bschek_fail_percent} onChange={(v) => set('bschek_fail_percent', v)} min={1} max={100} suffix="%" />
      </Row>
    </>
  );
}
