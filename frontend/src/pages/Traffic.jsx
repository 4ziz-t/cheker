import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { settingsApi, trafficApi } from '../api/index.js';
import { IconRefresh, IconSearch } from '../components/Icons.jsx';
import PageHeader, { EmptyState, ErrorBox } from '../components/PageHeader.jsx';
import { Switch } from '../components/SettingRow.jsx';
import Spinner from '../components/Spinner.jsx';
import { useToast } from '../components/Toast.jsx';
import usePolling from '../hooks/usePolling.js';
import { formatBytes, formatRelative, formatSpeed } from '../utils/format.js';
import '../styles/traffic.css';

const SORTS = [
  { key: '24h', label: 'За сутки' },
  { key: '1h', label: 'За час' },
  { key: 'rate', label: 'Скорость' },
  { key: 'new', label: 'Новые' },
];

/** 24 столбика — расход по часам за последние сутки. */
function Spark({ values, tone }) {
  const max = Math.max(...values, 1);
  return (
    <svg className={`tspark tspark--${tone}`} viewBox="0 0 96 24" preserveAspectRatio="none" aria-hidden="true">
      {values.map((v, i) => {
        const h = v ? Math.max((v / max) * 22, 1.5) : 0;
        return <rect key={i} x={i * 4} y={24 - h} width={3} height={h} rx={0.8} />;
      })}
    </svg>
  );
}

function UserRow({ u, highlight, onMute, busy }) {
  const ref = useRef(null);
  useEffect(() => {
    if (highlight) ref.current?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }, [highlight]);
  const tone = u.muted ? 'muted' : u.flag ? 'bad' : 'ok';
  return (
    <div ref={ref} className={`trow ${u.flag && !u.muted ? 'is-flagged' : ''} ${u.muted ? 'is-muted' : ''} ${highlight ? 'is-highlight' : ''}`}>
      <div className="trow__user">
        <div className="trow__name">
          <b>{u.username}</b>
          {u.is_new && <span className="tchip tchip--info">новый</span>}
          {u.status && u.status !== 'ACTIVE' && <span className="tchip">{u.status.toLowerCase()}</span>}
          {u.muted && <span className="tchip">не следим</span>}
        </div>
        <div className="trow__meta muted small">
          {u.telegram_id && <span className="mono">TG {u.telegram_id}</span>}
          {u.node && <span>нода {u.node}</span>}
          {u.created_at && <span>создан {formatRelative(u.created_at)}</span>}
        </div>
        {u.flag && (
          <div className={`trow__flag ${u.muted ? 'trow__flag--muted' : ''}`}>
            <b>{u.flag_title}</b>
            <span>{u.flag_text}</span>
          </div>
        )}
      </div>

      <div className="trow__cells">
        <div className="trow__cell" data-label="За час">
          <b>{formatBytes(u.bytes_1h)}</b>
        </div>
        <div className="trow__cell" data-label="За сутки">
          <b>{formatBytes(u.bytes_24h)}</b>
          {u.baseline_day ? <span className="muted small">обычно {formatBytes(u.baseline_day)}</span> : null}
        </div>
        <div className="trow__cell" data-label="За 7 дней">
          <span>{formatBytes(u.bytes_7d)}</span>
        </div>
        <div className="trow__cell" data-label="Скорость">
          <span>{u.rate_bps ? formatSpeed(u.rate_bps) : '—'}</span>
        </div>
        <div className="trow__cell trow__cell--spark" data-label="24 ч">
          <Spark values={u.spark || []} tone={tone} />
        </div>
      </div>

      <div className="trow__actions">
        <button
          type="button"
          className="btn btn--sm btn--ghost"
          disabled={busy}
          onClick={() => onMute(u, !u.muted)}
          title={u.muted ? 'Снова уведомлять об этом пользователе' : 'Не присылать уведомления об этом пользователе'}
        >
          {busy ? <Spinner size={14} /> : null}
          <span>{u.muted ? 'Следить' : 'Не следить'}</span>
        </button>
      </div>
    </div>
  );
}

export default function Traffic() {
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const focus = params.get('user');
  const [sort, setSort] = useState('24h');
  const [flagged, setFlagged] = useState(false);
  const [query, setQuery] = useState('');
  const [q, setQ] = useState('');
  const [busyUser, setBusyUser] = useState('');
  const [toggling, setToggling] = useState(false);
  const [polling, setPolling] = useState(false);

  // поиск — с небольшой задержкой, чтобы не дёргать сервер на каждую букву
  useEffect(() => {
    const t = setTimeout(() => setQ(query.trim()), 300);
    return () => clearTimeout(t);
  }, [query]);

  const load = useCallback(
    () => trafficApi.users({ sort, q, flagged, limit: focus ? 500 : 100 }),
    [sort, q, flagged, focus],
  );
  const { data, setData, error, loading, reload } = usePolling(load, 30000, [sort, q, flagged, focus]);
  const st = data?.status;

  const setEnabled = async (value) => {
    setToggling(true);
    try {
      await settingsApi.update({ traffic_enabled: value });
      toast.success(value ? 'Мониторинг трафика включён' : 'Мониторинг трафика выключен');
      await reload();
    } catch (e) {
      toast.error(e.message);
    } finally {
      setToggling(false);
    }
  };

  const pollNow = async () => {
    setPolling(true);
    try {
      await trafficApi.poll();
      toast.info('Снимаю счётчики пользователей…');
      setTimeout(() => {
        reload().finally(() => setPolling(false));
      }, 4000);
    } catch (e) {
      toast.error(e.message);
      setPolling(false);
    }
  };

  const mute = async (u, muted) => {
    setBusyUser(u.uuid);
    try {
      await trafficApi.mute(u.uuid, muted);
      setData({ ...data, items: data.items.map((x) => (x.uuid === u.uuid ? { ...x, muted } : x)) });
      toast.success(muted ? `${u.username}: уведомления выключены` : `${u.username}: снова следим`);
    } catch (e) {
      toast.error(e.message);
    } finally {
      setBusyUser('');
    }
  };

  const items = data?.items || [];
  const subtitle = useMemo(() => {
    if (!st) return '';
    if (!st.enabled) return 'Мониторинг выключен';
    const parts = [`Пользователей: ${data.total}`];
    parts.push(st.last_poll_at ? `обновлено ${formatRelative(st.last_poll_at)}` : 'ещё не опрашивали');
    return parts.join(' · ');
  }, [st, data]);

  return (
    <div className="page">
      <PageHeader
        title="Трафик пользователей"
        subtitle={subtitle}
        actions={
          <>
            {st && (
              <label className="tswitch" title="Главный выключатель модуля">
                <span>{st.enabled ? 'Включён' : 'Выключен'}</span>
                <Switch checked={st.enabled} disabled={toggling} onChange={setEnabled} label="Мониторинг трафика" />
              </label>
            )}
            {st?.enabled && (
              <button type="button" className="btn btn--primary" onClick={pollNow} disabled={polling || !st.remnawave}>
                {polling ? <Spinner size={16} /> : <IconRefresh size={18} />}
                <span>Обновить сейчас</span>
              </button>
            )}
          </>
        }
      />

      <ErrorBox error={error} onRetry={reload} />

      {st && !st.remnawave && (
        <div className="alert alert--warn">
          <span>
            Данные о трафике берутся из Remnawave — подключите панель в{' '}
            <Link to="/settings?tab=integrations">Настройки → Интеграции</Link>.
          </span>
        </div>
      )}
      {st?.enabled && st.error && <div className="alert alert--bad">Remnawave: {st.error}</div>}

      {st && !st.enabled ? (
        <section className="card panel toff">
          <h2 className="panel__title">Мониторинг трафика выключен</h2>
          <p className="muted">
            Когда включён, Cheker раз в несколько минут снимает счётчики трафика пользователей Remnawave и присылает в
            Telegram, если кто-то качает слишком много: новичок сразу тянет десятки гигабайт, кто-то часами держит
            высокую скорость (похоже на торрент) или расход резко вырос по сравнению с обычным. В панели ничего не
            меняется — решение остаётся за вами.
          </p>
          <div className="toff__actions">
            <button type="button" className="btn btn--primary" onClick={() => setEnabled(true)} disabled={toggling}>
              {toggling ? <Spinner size={16} /> : null}
              <span>Включить</span>
            </button>
            <Link to="/settings?tab=monitoring#traffic" className="btn btn--ghost">
              Пороги и правила
            </Link>
          </div>
        </section>
      ) : (
        <>
          <div className="toolbar">
            <div className="search">
              <IconSearch size={18} />
              <input
                className="input"
                placeholder="Имя пользователя или Telegram ID"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>
            <div className="chips">
              {SORTS.map((s) => (
                <button
                  key={s.key}
                  type="button"
                  className={`chip ${sort === s.key ? 'is-active' : ''}`}
                  onClick={() => setSort(s.key)}
                >
                  {s.label}
                </button>
              ))}
              <button
                type="button"
                className={`chip chip--flag ${flagged ? 'is-active' : ''}`}
                onClick={() => setFlagged((v) => !v)}
                title="Только те, у кого сейчас сработало правило"
              >
                Подозрительные
                <span className="chip__count">{data?.flagged ?? 0}</span>
              </button>
            </div>
            <Link to="/settings?tab=monitoring#traffic" className="btn btn--sm btn--ghost tlink">
              Правила
            </Link>
          </div>

          {focus && (
            <div className="alert alert--ok tfocus">
              <span>Показан пользователь из уведомления.</span>
              <button type="button" className="btn btn--sm btn--ghost" onClick={() => setParams({})}>
                Сбросить
              </button>
            </div>
          )}

          {loading && !data ? (
            <div className="page-loading">
              <Spinner size={28} />
            </div>
          ) : items.length === 0 ? (
            <EmptyState
              title={q || flagged ? 'Никого не найдено' : 'Данных пока нет'}
              text={
                q || flagged
                  ? ''
                  : 'Первый опрос только запоминает счётчики — расход появится после второго (через несколько минут)'
              }
            />
          ) : (
            <div className="tlist">
              <div className="trow trow--head" aria-hidden="true">
                <span>Пользователь</span>
                <div className="trow__cells">
                  <span>За час</span>
                  <span>За сутки</span>
                  <span>За 7 дней</span>
                  <span>Скорость</span>
                  <span>По часам, 24 ч</span>
                </div>
                <span />
              </div>
              {items.map((u) => (
                <UserRow key={u.uuid} u={u} highlight={u.uuid === focus} busy={busyUser === u.uuid} onMute={mute} />
              ))}
              {data.total > items.length && !q && !flagged && (
                <p className="muted small tlist__more">
                  Показаны первые {items.length} из {data.total} — остальные расходуют меньше. Найдите нужного поиском.
                </p>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
