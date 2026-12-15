/** Строительные блоки страницы настроек: секция-карточка, строка «название — поле», компактные поля. */

export function Section({ id, title, actions, children, className = '' }) {
  return (
    <section id={id} className={`card sset ${className}`}>
      {(title || actions) && (
        <div className="sset__head">
          {title && <h2 className="sset__title">{title}</h2>}
          {actions}
        </div>
      )}
      <div className="sset__body">{children}</div>
    </section>
  );
}

/** Строка настройки: слева название и короткая подсказка, справа поле. */
export function Row({ label, hint, children, wide }) {
  return (
    <div className={`srow ${wide ? 'srow--wide' : ''}`}>
      <div className="srow__text">
        <span className="srow__label">{label}</span>
        {hint && <span className="srow__hint">{hint}</span>}
      </div>
      <div className="srow__control">{children}</div>
    </div>
  );
}

/** Число с единицей измерения справа. Пустое поле — '' (сохранение подскажет ошибку). */
export function Num({ value, onChange, min, max, step, suffix, width }) {
  return (
    <label className="snum">
      <input
        className="snum__input"
        type="number"
        min={min}
        max={max}
        step={step}
        style={width ? { width } : undefined}
        value={value ?? ''}
        onChange={(e) => onChange(e.target.value === '' ? '' : Number(e.target.value))}
      />
      {suffix && <span className="snum__suffix">{suffix}</span>}
    </label>
  );
}

/** Переключатель без подписи (подпись — в строке). */
export function Switch({ checked, onChange, disabled, label }) {
  return (
    <label className={`toggle ${disabled ? 'is-disabled' : ''}`} aria-label={label}>
      <input type="checkbox" checked={!!checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="toggle__track">
        <span className="toggle__thumb" />
      </span>
    </label>
  );
}

/** Выбор одного из нескольких вариантов — компактные «таблетки». */
export function Segmented({ value, options, onChange }) {
  return (
    <div className="sseg" role="radiogroup">
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={value === o.value}
          title={o.title}
          className={`sseg__item ${value === o.value ? 'is-on' : ''}`}
          onClick={() => onChange(o.value)}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}
