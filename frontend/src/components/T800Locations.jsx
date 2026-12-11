import { useCallback, useEffect, useRef, useState } from 'react';
import { settingsApi, t800Api } from '../api/index.js';
import Badge from './Badge.jsx';
import { IconCheck, IconPlus, IconRefresh, IconTrash, IconX } from './Icons.jsx';
import { ConfirmModal } from './Modal.jsx';
import Spinner from './Spinner.jsx';
import { useToast } from './Toast.jsx';

const STATE = {
  ready: { text: 'работает', cls: 'loc__state--ok' },
  manual: { text: 'вручную', cls: 'loc__state--ok' },
  installing: { text: 'устанавливается…', cls: 'text-warn' },
  error: { text: 'ошибка', cls: 'text-bad' },
};

const EMPTY = { name: '', host: '', password: '', ssh_port: 22, url: '', token: '' };

function LocationCard({ loc, index, onChanged, onDelete }) {
  const toast = useToast();
  const [showLog, setShowLog] = useState(loc.status === 'installing' || loc.status === 'error');
  const [retry, setRetry] = useState(false);
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const logRef = useRef(null);
  const st = STATE[loc.status] || STATE.error;
  const on = loc.status === 'ready' || loc.status === 'manual';

  useEffect(() => {
    if (loc.status === 'installing') setShowLog(true);
  }, [loc.status]);

  useEffect(() => {
    if (showLog && logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [showLog, loc.log]);

  const reinstall = async () => {
    setBusy(true);
    try {
      // «Переустановить» ставит заново даже работающий агент; «Повторить» после ошибки — сначала ищет готовый
      const force = loc.status !== 'error';
      onChanged(await t800Api.install({ name: loc.name, host: loc.host, password, ssh_port: 22, force }));
      setRetry(false);
      setPassword('');
    } catch (e) {
      toast.error(e.message);
    } finally {
      setBusy(false);
    }
  };

  const cancel = async () => {
    try {
      onChanged(await t800Api.cancel(loc.id));
    } catch (e) {
      toast.error(e.message);
    }
  };

  return (
    <div className={`loc ${on ? 'is-on' : ''}`}>
      <div className="loc__head">
        <span className="loc__badge">RU {index}</span>
        <b className="loc__title" title={loc.name}>
          {loc.name}
        </b>
        <span className={`loc__state ${st.cls}`}>{st.text}</span>
      </div>
      <div className="muted small mono" style={{ overflowWrap: 'anywhere' }}>
        {loc.host && <div>Сервер: {loc.host}</div>}
        {loc.url && <div>API: {loc.url}</div>}
      </div>
      {loc.message && <div className={`small ${loc.status === 'error' ? 'text-bad' : 'muted'}`}>{loc.message}</div>}

      {showLog && loc.log?.length > 0 && (
        <pre ref={logRef} className="t800-log">
          {loc.log.join('\n')}
        </pre>
      )}

      {retry && (
        <div className="integration__row">
          <input
            className="input mono"
            type="password"
            autoComplete="new-password"
            placeholder="Пароль root"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          <button type="button" className="btn btn--primary btn--sm" disabled={busy || !password} onClick={reinstall}>
            {busy ? <Spinner size={14} /> : 'Установить'}
          </button>
        </div>
      )}

      <div className="integration__actions" style={{ justifyContent: 'flex-start', flexWrap: 'wrap' }}>
        {loc.log?.length > 0 && (
          <button type="button" className="btn btn--ghost btn--sm" onClick={() => setShowLog((v) => !v)}>
            {showLog ? 'Скрыть журнал' : 'Журнал'}
          </button>
        )}
        {loc.status === 'installing' ? (
          <button type="button" className="btn btn--ghost btn--sm" onClick={cancel}>
            <IconX size={15} />
            <span>Остановить</span>
          </button>
        ) : (
          loc.host && (
            <button type="button" className="btn btn--ghost btn--sm" onClick={() => setRetry((v) => !v)}>
              <IconRefresh size={15} />
              <span>{loc.status === 'error' ? 'Повторить' : 'Переустановить'}</span>
            </button>
          )
        )}
        <button
          type="button"
          className="icon-btn icon-btn--danger"
          title="Убрать локацию из Cheker"
          onClick={() => onDelete(loc)}
          style={{ marginLeft: 'auto' }}
        >
          <IconTrash size={17} />
        </button>
      </div>
    </div>
  );
}

/** Карточка «T-800» во вкладке «Интеграции»: Европа + сколько угодно локаций в России. */
export default function T800Locations({ title, onChanged }) {
  const toast = useToast();
  const [list, setList] = useState(null);
  const [error, setError] = useState('');
  const [mode, setMode] = useState(null); // null | 'auto' | 'manual'
  const [form, setForm] = useState(EMPTY);
  const [busy, setBusy] = useState(false);
  const [toDelete, setToDelete] = useState(null);
  const [deleting, setDeleting] = useState(false);
  const [test, setTest] = useState(null);

  const load = useCallback(() => {
    t800Api
      .list()
      .then((data) => {
        setList(data);
        setError('');
      })
      .catch((e) => setError(e.message));
  }, []);

  useEffect(load, [load]);

  // пока идёт установка — обновляем журнал каждые 3 секунды
  const installing = (list || []).some((l) => l.status === 'installing');
  useEffect(() => {
    if (!installing) return undefined;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [installing, load]);

  const changed = (data) => {
    setList(data);
    onChanged?.();
  };

  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    try {
      if (mode === 'auto') {
        changed(
          await t800Api.install({
            name: form.name,
            host: form.host.trim(),
            password: form.password,
            ssh_port: Number(form.ssh_port) || 22,
          }),
        );
        toast.success('Установка начата — журнал виден в карточке локации');
      } else {
        changed(await t800Api.manual({ name: form.name, url: form.url, token: form.token }));
        toast.success('Локация добавлена');
      }
      setForm(EMPTY);
      setMode(null);
    } catch (err) {
      toast.error(err.message);
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    setDeleting(true);
    try {
      changed(await t800Api.remove(toDelete.id));
      setToDelete(null);
    } catch (e) {
      toast.error(e.message);
    } finally {
      setDeleting(false);
    }
  };

  const runTest = async () => {
    setTest('loading');
    try {
      setTest(await settingsApi.testIntegration('t800'));
    } catch (e) {
      setTest({ ok: false, message: e.message });
    }
  };

  const working = (list || []).filter((l) => l.status === 'ready' || l.status === 'manual').length;

  return (
    <section className="card panel integration integration--wide">
      <div className="panel__head">
        <h2 className="panel__title">{title}</h2>
        {working ? <Badge tone="ok">Локаций в РФ: {working}</Badge> : <Badge tone="warn">Не настроено</Badge>}
      </div>

      {error && <div className="alert alert--bad">{error}</div>}
      {!list && !error && <Spinner size={22} />}

      {list && (
        <div className="loc-list">
          <div className="loc loc--builtin">
            <div className="loc__head">
              <span className="loc__badge loc__badge--eu">EU</span>
              <b className="loc__title">Европа</b>
              <span className="loc__state loc__state--ok">встроена</span>
            </div>
            <p className="field__hint">
              Контрольная точка — проверка идёт прямо с этого сервера. Если отсюда SSH отвечает, а из ваших локаций в
              РФ нет — IP в бане.
            </p>
          </div>
          {list.map((loc, i) => (
            <LocationCard key={loc.id} loc={loc} index={i + 1} onChanged={changed} onDelete={setToDelete} />
          ))}
        </div>
      )}

      {mode ? (
        <form className="loc t800-add" onSubmit={submit}>
          <div className="seg-choice" role="radiogroup">
            <button
              type="button"
              role="radio"
              aria-checked={mode === 'auto'}
              className={`seg-choice__item ${mode === 'auto' ? 'is-on' : ''}`}
              onClick={() => setMode('auto')}
            >
              <b>Установить на сервер</b>
              <span>Cheker сам подключится по SSH и поставит Docker и агент</span>
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={mode === 'manual'}
              className={`seg-choice__item ${mode === 'manual' ? 'is-on' : ''}`}
              onClick={() => setMode('manual')}
            >
              <b>Уже установлен</b>
              <span>Указать URL и ключ работающего агента check-ip</span>
            </button>
          </div>

          <label className="field">
            <span className="field__label">Название локации</span>
            <input
              className="input"
              required
              maxLength={80}
              placeholder="Например: Москва · МТС"
              value={form.name}
              onChange={(e) => set('name', e.target.value)}
            />
          </label>

          {mode === 'auto' ? (
            <>
              <div className="integration__row">
                <label className="field" style={{ flex: 1 }}>
                  <span className="field__label">IP-адрес сервера</span>
                  <input
                    className="input mono"
                    required
                    inputMode="decimal"
                    placeholder="77.105.144.89"
                    value={form.host}
                    onChange={(e) => set('host', e.target.value)}
                  />
                </label>
                <label className="field" style={{ width: 110 }}>
                  <span className="field__label">Порт SSH</span>
                  <input
                    className="input mono"
                    type="number"
                    min={1}
                    max={65535}
                    value={form.ssh_port}
                    onChange={(e) => set('ssh_port', e.target.value)}
                  />
                </label>
              </div>
              <label className="field">
                <span className="field__label">Пароль root</span>
                <input
                  className="input mono"
                  type="password"
                  required
                  autoComplete="new-password"
                  value={form.password}
                  onChange={(e) => set('password', e.target.value)}
                />
                <span className="field__hint">
                  Нужен только на время установки и нигде не сохраняется. Если агент на сервере уже стоит и работает,
                  Cheker просто сохранит его, ничего не переустанавливая. Иначе на сервере должны быть свободны порты 80
                  и 443. Адрес агента — https://{form.host.trim() || '<ip>'}.nip.io, сертификат выпустит Caddy.
                  Установка занимает 3–10 минут.
                </span>
              </label>
            </>
          ) : (
            <>
              <label className="field">
                <span className="field__label">URL API</span>
                <input
                  className="input mono"
                  required
                  placeholder="https://77.105.144.89.nip.io"
                  value={form.url}
                  onChange={(e) => set('url', e.target.value)}
                />
              </label>
              <label className="field">
                <span className="field__label">API-ключ (X-Api-Key)</span>
                <input
                  className="input mono"
                  type="password"
                  autoComplete="off"
                  placeholder="API_KEY из .env агента; пусто — если ключ выключен"
                  value={form.token}
                  onChange={(e) => set('token', e.target.value)}
                />
              </label>
            </>
          )}

          <div className="integration__actions">
            <button type="button" className="btn btn--ghost btn--sm" onClick={() => setMode(null)} disabled={busy}>
              Отмена
            </button>
            <button type="submit" className="btn btn--primary btn--sm" disabled={busy}>
              {busy ? <Spinner size={14} /> : null}
              <span>{mode === 'auto' ? 'Подключиться и установить' : 'Добавить'}</span>
            </button>
          </div>
        </form>
      ) : null}

      {test && test !== 'loading' && (
        <div className={`alert ${test.ok ? 'alert--ok' : 'alert--bad'}`}>
          {test.ok ? <IconCheck size={18} /> : <IconX size={18} />}
          <span>{test.message}</span>
        </div>
      )}

      <div className="integration__actions">
        <button type="button" className="btn btn--ghost btn--sm" onClick={runTest} disabled={test === 'loading'}>
          {test === 'loading' ? <Spinner size={14} /> : null}
          <span>Проверить</span>
        </button>
        {!mode && (
          <button type="button" className="btn btn--primary btn--sm" onClick={() => setMode('auto')}>
            <IconPlus size={15} />
            <span>Добавить локацию в РФ</span>
          </button>
        )}
      </div>

      {toDelete && (
        <ConfirmModal
          title="Убрать локацию?"
          text={`«${toDelete.name}» больше не будет участвовать в проверках T-800. Агент на сервере${
            toDelete.host ? ` ${toDelete.host}` : ''
          } останется работать — его можно удалить вручную: cd /opt/cheker-t800 && docker compose down.`}
          confirmText="Убрать"
          danger
          busy={deleting}
          onConfirm={remove}
          onClose={() => setToDelete(null)}
        />
      )}
    </section>
  );
}
