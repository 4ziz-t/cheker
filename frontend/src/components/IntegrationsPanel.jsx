import { useEffect, useState } from 'react';
import { settingsApi } from '../api/index.js';
import Badge from './Badge.jsx';
import { IconCheck, IconX } from './Icons.jsx';
import Spinner from './Spinner.jsx';
import T800Locations from './T800Locations.jsx';
import { useToast } from './Toast.jsx';

// необязательные поля — без них интеграция всё равно считается настроенной
const OPTIONAL = ['remnawave_api_key', 'cloudflare_account_id'];

// T-800: подгруппы-локации. Европа встроена (этот сервер), 1 и 2 — ваши серверы с check-ip
const SECTIONS = {
  t800: {
    '1': { badge: 'LOC 1', title: 'Локация 1' },
    '2': { badge: 'LOC 2', title: 'Локация 2' },
  },
};

// бот для трафика необязателен: незаданные поля берутся у основного бота
const FALLBACK_GROUP = 'telegram_traffic';

/** Настроена ли интеграция: для T-800 — хотя бы одна локация с URL. */
function isConfigured(group, fields) {
  if (group === 't800') return fields.some((f) => f.key.endsWith('url') && f.is_set);
  if (group === FALLBACK_GROUP) return fields.some((f) => f.is_set);
  return fields.every((f) => f.is_set || OPTIONAL.includes(f.key));
}

const SOURCE_LABEL = {
  panel: { text: 'из панели', tone: 'ok' },
  env: { text: 'из .env', tone: 'muted' },
  none: { text: 'не задано', tone: 'warn' },
};

function IntegrationCard({ group, title, fields, onSaved }) {
  const toast = useToast();
  const [draft, setDraft] = useState({});
  const [busy, setBusy] = useState(false);
  const [test, setTest] = useState(null); // {ok, message} | 'loading'

  const configured = isConfigured(group, fields);
  const sections = SECTIONS[group];
  const dirty = Object.values(draft).some((v) => v !== undefined);

  const save = async (values) => {
    setBusy(true);
    try {
      const res = await settingsApi.updateIntegrations(values);
      setDraft({});
      setTest(null);
      onSaved(res);
      toast.success(`${title}: сохранено`);
    } catch (e) {
      toast.error(e.message);
    } finally {
      setBusy(false);
    }
  };

  const runTest = async () => {
    setTest('loading');
    try {
      setTest(await settingsApi.testIntegration(group));
    } catch (e) {
      setTest({ ok: false, message: e.message });
    }
  };

  const renderField = (f) => {
    const src =
      group === FALLBACK_GROUP && f.source === 'none'
        ? { text: 'как у основного бота', tone: 'muted' }
        : SOURCE_LABEL[f.source];
    const value = draft[f.key];
    return (
      <label key={f.key} className="field">
        <span className="field__label integration__label">
          {f.title}
          <span className={`integration__src text-${src.tone}`}>{src.text}</span>
        </span>
        <div className="integration__row">
          <input
            className="input mono"
            type={f.secret ? 'password' : 'text'}
            autoComplete="off"
            spellCheck={false}
            placeholder={f.secret ? (f.is_set ? `${f.value} — введите новый, чтобы заменить` : 'не задан') : f.hint}
            value={value ?? (f.secret ? '' : f.value)}
            onChange={(e) => setDraft((d) => ({ ...d, [f.key]: e.target.value }))}
          />
          {f.source === 'panel' && (
            <button
              type="button"
              className="icon-btn icon-btn--danger"
              title="Удалить значение из панели (вернуться к .env)"
              disabled={busy}
              onClick={() => save({ [f.key]: '' })}
            >
              <IconX size={18} />
            </button>
          )}
        </div>
        {f.hint && f.secret && <span className="field__hint">{f.hint}</span>}
      </label>
    );
  };

  return (
    <section className={`card panel integration ${sections ? 'integration--wide' : ''}`}>
      <div className="panel__head">
        <h2 className="panel__title">{title}</h2>
        {configured ? (
          <Badge tone="ok">Настроено</Badge>
        ) : group === FALLBACK_GROUP ? (
          <Badge tone="muted">Основной бот</Badge>
        ) : (
          <Badge tone="warn">Не настроено</Badge>
        )}
      </div>

      {sections ? (
        <div className="loc-list">
          <div className="loc loc--builtin">
            <div className="loc__head">
              <span className="loc__badge loc__badge--eu">EU</span>
              <b className="loc__title">Европа</b>
              <span className="loc__state loc__state--ok">встроена</span>
            </div>
            <p className="field__hint">
              Контрольная точка — проверка идёт прямо с этого сервера. Если отсюда SSH отвечает, а из ваших локаций
              нет — IP в бане.
            </p>
          </div>
          {Object.entries(sections).map(([key, sec]) => {
            const list = fields.filter((f) => f.section === key);
            const nameField = list.find((f) => !f.key.endsWith('url') && !f.secret);
            const name = (draft[nameField?.key] ?? nameField?.value) || sec.title;
            const on = list.some((f) => f.key.endsWith('url') && f.is_set);
            return (
              <div key={key} className={`loc ${on ? 'is-on' : ''}`}>
                <div className="loc__head">
                  <span className="loc__badge">{sec.badge}</span>
                  <b className="loc__title">{name}</b>
                  <span className={`loc__state ${on ? 'loc__state--ok' : ''}`}>{on ? 'подключена' : 'не задана'}</span>
                </div>
                <div className="form">{list.map(renderField)}</div>
              </div>
            );
          })}
        </div>
      ) : (
        <div className="form">{fields.map(renderField)}</div>
      )}

      {test && test !== 'loading' && (
        <div className={`alert ${test.ok ? 'alert--ok' : 'alert--bad'}`}>
          {test.ok ? <IconCheck size={18} /> : <IconX size={18} />}
          <span>{test.message}</span>
        </div>
      )}

      <div className="integration__actions">
        <button type="button" className="btn btn--ghost btn--sm" onClick={runTest} disabled={busy || test === 'loading'}>
          {test === 'loading' ? <Spinner size={14} /> : null}
          <span>Проверить</span>
        </button>
        <button
          type="button"
          className="btn btn--primary btn--sm"
          disabled={busy || !dirty}
          onClick={() => {
            const values = {};
            Object.entries(draft).forEach(([k, v]) => {
              // пустое поле секрета = «не менять»
              const field = fields.find((f) => f.key === k);
              if (field.secret && v === '') return;
              values[k] = v;
            });
            save(values);
          }}
        >
          {busy ? 'Сохраняю…' : 'Сохранить'}
        </button>
      </div>
    </section>
  );
}

export default function IntegrationsPanel({ onChanged }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    settingsApi
      .integrations()
      .then(setData)
      .catch((e) => setError(e.message));
  }, []);

  if (error) return <div className="alert alert--bad">{error}</div>;
  if (!data) return <Spinner size={22} />;

  return (
    <div className="integrations-grid">
      {Object.entries(data.groups).map(([group, title]) =>
        group === 't800' ? (
          <T800Locations key={group} title={title} onChanged={onChanged} />
        ) : (
        <IntegrationCard
          key={group}
          group={group}
          title={title}
          fields={data.fields.filter((f) => f.group === group)}
          onSaved={(res) => {
            setData(res);
            onChanged?.();
          }}
        />
        ),
      )}
    </div>
  );
}
