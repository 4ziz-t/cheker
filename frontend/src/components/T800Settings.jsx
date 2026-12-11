const MODES = [
  { value: 100, title: 'Из всех локаций', text: 'Бан, только если SSH не открывается ни из одной вашей локации' },
  { value: 50, title: 'Хотя бы из одной', text: 'Бан, если SSH не открывается хотя бы из одной локации из двух' },
];

export default function T800Settings({ form, set }) {
  const current = Number(form.t800_fail_percent) >= 100 ? 100 : 50;
  return (
    <div className="form">
      <p className="field__hint">
        Подключаемся к порту 22 и ждём SSH-баннер — из ваших двух локаций и с этого сервера в Европе. Если из Европы
        SSH отвечает, а из локаций нет — это бан. Если не отвечает нигде — это не бан, а неработающий сервер: такая
        проверка не засчитывается. Локации задаются в «Интеграции → T-800».
      </p>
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
          T-800 входит в общий итог наравне с остальными источниками. Если при таком проходе T-800 поменял мнение об IP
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
