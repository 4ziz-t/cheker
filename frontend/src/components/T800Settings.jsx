const MODES = [
  { value: 100, title: 'Из всех локаций', text: 'Бан, только если SSH не открывается ни из одной вашей локации в РФ' },
  { value: 50, title: 'Из половины', text: 'Бан, если SSH не открывается из половины локаций в РФ и больше' },
  { value: 1, title: 'Хотя бы из одной', text: 'Бан, если SSH не открывается хотя бы из одной локации в РФ' },
];

export default function T800Settings({ form, set }) {
  const pct = Number(form.t800_fail_percent);
  const current = pct >= 100 ? 100 : pct >= 50 ? 50 : 1;
  return (
    <div className="form">
      <label className="field">
        <span className="field__label">Проверять все IP в базе каждые</span>
        <div className="input-suffix" style={{ maxWidth: 200 }}>
          <input
            className="input"
            type="number"
            min={0}
            max={1440}
            value={form.t800_sweep_minutes ?? ''}
            onChange={(e) => set('t800_sweep_minutes', e.target.value === '' ? '' : Number(e.target.value))}
          />
          <span>мин</span>
        </div>
        <span className="field__hint">
          Если при проходе T-800 поменял мнение об IP
          (был доступен — стал в бане или наоборот), этот IP сразу перепроверяется всеми источниками — по итогу
          приходит уведомление и, если включено, меняется IP. 0 — не проверять по расписанию.
        </span>
      </label>
      <div className="field">
        <span className="field__label">Считать баном, когда SSH не открывается</span>
        <div className="seg-choice" role="radiogroup">
          {MODES.map((m) => (
            <button
              key={m.value}
              type="button"
              role="radio"
              aria-checked={current === m.value}
              className={`seg-choice__item ${current === m.value ? 'is-on' : ''}`}
              onClick={() => set('t800_fail_percent', m.value)}
            >
              <b>{m.title}</b>
              <span>{m.text}</span>
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
