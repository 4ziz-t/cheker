import { formatRelative } from '../utils/format.js';

const STATUS = {
  open: { tone: 'ok', label: 'Не в бане' },
  partial: { tone: 'warn', label: 'Не в бане · открывается не везде' },
  blocked: { tone: 'bad', label: 'В бане' },
  down: { tone: 'muted', label: 'Сервер не отвечает нигде' },
  unknown: { tone: 'muted', label: 'Нельзя определить' },
  no_locations: { tone: 'muted', label: 'Нет локаций' },
};

const POINT = {
  ok: { tone: 'ok', label: 'открывается' },
  fail: { tone: 'bad', label: 'в бане' },
  none: { tone: 'muted', label: 'нет ответа' },
  error: { tone: 'muted', label: 'ошибка API' },
};

export function t800Status(d) {
  return STATUS[d?.status] || { tone: 'muted', label: 'Нет данных' };
}

function Point({ p }) {
  const control = p.kind === 'control';
  // Европа — контрольная точка: там «не открывается» значит, что сервер может не работать, а не бан
  const st = control && p.state === 'fail' ? { tone: 'bad', label: 'не открывается' } : POINT[p.state] || POINT.none;
  return (
    <li className={`atlas-point atlas-point--${st.tone}`}>
      <span className={`atlas-point__region ${control ? 't800-region--eu' : ''}`}>{control ? 'EU' : 'LOC'}</span>
      <span className="atlas-point__place">
        <b>{p.name}</b>
        <span className="muted small">
          {control ? 'контрольная точка · этот сервер' : p.text}
          {control && p.state !== 'ok' && p.text ? ` · ${p.text}` : ''}
          {p.banner ? ` · ${p.banner}` : ''}
        </span>
      </span>
      <span className="atlas-point__rtt">{p.state === 'ok' && p.latency_ms != null ? `${p.latency_ms} мс` : ''}</span>
      <span className={`atlas-point__state atlas-point__state--${st.tone}`}>{st.label}</span>
    </li>
  );
}

/** Результат T-800 (SSH :22 из трёх локаций). compact — одной строкой (список IP домена). */
export default function T800Result({ d, compact = false }) {
  if (!d || !Array.isArray(d.points)) return null;
  const st = t800Status(d);
  const remote = d.points.filter((p) => p.kind === 'remote');
  const europe = d.points.find((p) => p.kind === 'control');
  const euTone = POINT[europe?.state]?.tone || 'muted';

  if (compact) {
    return (
      <span className="atlas-inline">
        <span className={`atlas-pill atlas-pill--${st.tone}`}>{st.label}</span>
        <span className="atlas-inline__dots">
          {remote.map((p, i) => (
            <span
              key={i}
              className={`atlas-dot atlas-dot--${POINT[p.state]?.tone || 'muted'}`}
              title={`${p.name}: ${POINT[p.state]?.label || p.text}`}
            />
          ))}
          <span className="muted small">
            РФ {d.remote_ok}/{d.remote_answered || d.remote_total}
          </span>
        </span>
        {europe && (
          <span className={`muted small ${euTone === 'bad' ? 'text-bad' : ''}`}>
            Европа {europe.state === 'ok' ? '✓' : europe.state === 'fail' ? '✗' : '—'}
          </span>
        )}
      </span>
    );
  }

  return (
    <div className={`atlas t800 atlas--${st.tone}`}>
      <div className="atlas__head">
        <span className={`atlas-pill atlas-pill--${st.tone} atlas-pill--lg`}>{st.label}</span>
        {d.verdict && <span className="atlas__reason">{d.verdict}</span>}
      </div>

      <div className="atlas__stats">
        <div className="atlas-stat">
          <span className="atlas-stat__label">Ваши локации</span>
          <span className="atlas-stat__value">
            {d.remote_ok ?? 0}
            <span className="muted"> из {d.remote_answered || d.remote_total || 0}</span>
          </span>
          <span className="atlas-stat__bar">
            {remote.map((p, i) => (
              <span
                key={i}
                className={`atlas-stat__seg atlas-stat__seg--${p.state === 'ok' ? 'ok' : p.state === 'fail' ? 'bad' : 'muted'}`}
              />
            ))}
          </span>
        </div>
        <div className="atlas-stat">
          <span className="atlas-stat__label">Контроль из Европы</span>
          <span className={`atlas-stat__value text-${euTone === 'muted' ? 'warn' : euTone}`}>
            {europe?.state === 'ok' ? 'открывается' : europe?.state === 'fail' ? 'не открывается' : europe?.text || '—'}
          </span>
          <span className="muted small">
            {europe?.state === 'ok'
              ? 'значит, сам сервер работает'
              : d.europe_alive
                ? 'сервер отвечает, дальше SSH режется'
                : europe?.state === 'fail'
                  ? 'сервер может не работать'
                  : 'из Европы проверить не удалось'}
          </span>
        </div>
        <div className="atlas-stat">
          <span className="atlas-stat__label">Проверка</span>
          <span className="atlas-stat__value">SSH :{d.port || 22}</span>
          <span className="muted small">рукопожатие SSH</span>
        </div>
      </div>

      <ul className="atlas__points">
        {d.points.map((p, i) => (
          <Point key={i} p={p} />
        ))}
      </ul>

      {d.checked_at && (
        <div className="atlas__foot muted small">
          <span>проверено {formatRelative(new Date(d.checked_at * 1000).toISOString())}</span>
        </div>
      )}
    </div>
  );
}
