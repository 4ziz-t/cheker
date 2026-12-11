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
