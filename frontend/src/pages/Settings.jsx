import { useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { dashboardApi, settingsApi } from '../api/index.js';
import { IconLogout, IconSend } from '../components/Icons.jsx';
import IntegrationsPanel from '../components/IntegrationsPanel.jsx';
import AtlasSettings from '../components/AtlasSettings.jsx';
import LatencyLabSettings from '../components/LatencyLabSettings.jsx';
import BschekSettings from '../components/BschekSettings.jsx';
import T800Settings from '../components/T800Settings.jsx';
import PageHeader, { ErrorBox } from '../components/PageHeader.jsx';
import { Num, Row, Section, Switch } from '../components/SettingRow.jsx';
import Spinner from '../components/Spinner.jsx';
import { useToast } from '../components/Toast.jsx';
import '../styles/settings.css';

const TABS = [
  { key: 'integrations', label: 'Интеграции' },
  { key: 'monitoring', label: 'Мониторинг' },
  { key: 'sources', label: 'Источники' },
  { key: 'notify', label: 'Уведомления' },
];
// старые ссылки на вкладки
const TAB_ALIAS = { checks: 'monitoring', system: 'monitoring' };

// какие источники имеют свой блок настроек
const SOURCE_SETTINGS = {
  atlas: AtlasSettings,
  latencylab: LatencyLabSettings,
  bschek: BschekSettings,
  t800: T800Settings,
};

// уведомления по группам (типы, которых здесь нет, попадут в «Другое»)
const NOTIFY_GROUPS = [
  { title: 'Ноды и скорость', keys: ['speed_drop', 'node_suspect', 'node_offline', 'node_online'] },
  {
    title: 'IP и домены',
    keys: ['ip_blocked', 'ip_unblocked', 'ip_switched_auto', 'ip_switched_manual', 'no_available_ips', 'dns_changed', 'domain_imported'],
  },
  { title: 'Пользователи', keys: ['traffic_heavy'] },
  { title: 'Система', keys: ['integration_error', 'security', 'daily_summary'] },
];

export default function Settings({ onLogout }) {
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const tab = TAB_ALIAS[params.get('tab')] || (TABS.some((t) => t.key === params.get('tab')) ? params.get('tab') : 'integrations');

  const [meta, setMeta] = useState(null);
  const [saved, setSaved] = useState(null);
  const [form, setForm] = useState(null);
  const [status, setStatus] = useState(null);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState('');
  const [checkerStatus, setCheckerStatus] = useState({});

  const loadCheckerStatus = () => settingsApi.checkersStatus().then(setCheckerStatus).catch(() => {});

  const load = async () => {
    try {
      const [s, st] = await Promise.all([settingsApi.get(), dashboardApi.status()]);
      setMeta({ eventTypes: s.event_types, checkers: s.checkers });
      setSaved(s.values);
      setForm(s.values);
      setStatus(st);
      setError(null);
    } catch (e) {
      setError(e);
    }
  };

  useEffect(() => {
    load();
    loadCheckerStatus();
  }, []);

  // ссылка вида /settings?tab=monitoring#traffic — прокрутить к нужному блоку, когда он появится
  const hash = typeof window !== 'undefined' ? window.location.hash.slice(1) : '';
  useEffect(() => {
    if (!form || !hash) return undefined;
    const t = setTimeout(() => document.getElementById(hash)?.scrollIntoView({ block: 'start' }), 50);
    return () => clearTimeout(t);
  }, [!!form, tab, hash]); // eslint-disable-line react-hooks/exhaustive-deps

  const dirty = useMemo(() => JSON.stringify(form) !== JSON.stringify(saved), [form, saved]);
  const set = (key, value) => setForm((f) => ({ ...f, [key]: value }));

  const save = async () => {
    setSaving(true);
    try {
      const res = await settingsApi.update(form);
      setSaved(res.values);
      setForm(res.values);
      toast.success('Настройки сохранены');
    } catch (e) {
      toast.error(e.message);
    } finally {
      setSaving(false);
    }
  };

  const test = async (kind) => {
    setTesting(kind);
    try {
      if (kind === 'telegram') await settingsApi.testTelegram();
      else await settingsApi.testSummary();
      toast.success('Отправлено в Telegram');
    } catch (e) {
      toast.error(e.message);
    } finally {
      setTesting('');
    }
  };

  const header = (
    <PageHeader
      title="Настройки"
      actions={
        <button type="button" className="btn btn--ghost btn--danger-text" onClick={onLogout}>
          <IconLogout size={18} />
          <span>Выйти</span>
        </button>
      }
    />
  );

  if (!form) {
    return (
      <div className="page">
        {header}
        {error ? (
          <ErrorBox error={error} onRetry={load} />
        ) : (
          <div className="page-loading">
            <Spinner size={28} />
          </div>
        )}
      </div>
    );
  }

  const toggleChecker = (name, on) => {
    const metaItem = meta.checkers.find((c) => c.name === name);
    // observation-only источники всегда включены — только наблюдение, в итог не входят
    if (metaItem?.observation_only) return;
    const list = new Set(form.enabled_checkers);
    if (on) list.add(name);
    else list.delete(name);
    // observation-only всегда остаются в списке
    meta.checkers.filter((c) => c.observation_only).forEach((c) => list.add(c.name));
    // сохраняем порядок из реестра
    set(
      'enabled_checkers',
      meta.checkers.map((c) => c.name).filter((n) => list.has(n)),
    );
  };

  return (
    <div className="page page--settings">
      {header}

      <nav className="tabs" role="tablist">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            className={`tabs__item ${tab === t.key ? 'is-active' : ''}`}
            onClick={() => setParams({ tab: t.key }, { replace: true })}
          >
            {t.label}
          </button>
        ))}
      </nav>

      {tab === 'integrations' && <IntegrationsPanel onChanged={loadCheckerStatus} />}

      {tab === 'monitoring' && (
        <>
          <div className="sgrid">
            <Section title="Скорость нод">
              <Row label="Скорость упала на" hint="от нормы — и начинается проверка IP">
                <Num value={form.speed_drop_percent} onChange={(v) => set('speed_drop_percent', v)} min={10} max={100} suffix="%" />
              </Row>
              <Row label="Норма — средняя за">
                <Num value={form.speed_baseline_hours} onChange={(v) => set('speed_baseline_hours', v)} min={1} max={48} suffix="ч" />
              </Row>
              <Row label="Текущая — средняя за">
                <Num value={form.speed_window_minutes} onChange={(v) => set('speed_window_minutes', v)} min={1} max={60} suffix="мин" />
              </Row>
              <Row label="Падение держится" hint="0 — проверять сразу">
                <Num value={form.speed_confirm_minutes} onChange={(v) => set('speed_confirm_minutes', v)} min={0} max={240} suffix="мин" />
              </Row>
              <Row label="Не следить, если норма ниже" hint="на пустых нодах скорость скачет">
                <Num value={form.speed_min_baseline_mbps} onChange={(v) => set('speed_min_baseline_mbps', v)} min={0} step={0.1} suffix="Мбит/с" />
              </Row>
            </Section>

            <Section title="Ноды Remnawave">
              <Row label="Опрос нод каждые">
                <Num value={form.node_poll_interval_seconds} onChange={(v) => set('node_poll_interval_seconds', v)} min={10} max={3600} suffix="сек" />
              </Row>
              <Row label="«Нода недоступна» через" hint="короткие отвалы не в счёт">
                <Num value={form.node_offline_alert_minutes} onChange={(v) => set('node_offline_alert_minutes', v)} min={1} max={1440} suffix="мин" />
              </Row>
              <Row label="Повторять, пока недоступна" hint="0 — одно уведомление">
                <Num value={form.node_offline_repeat_minutes} onChange={(v) => set('node_offline_repeat_minutes', v)} min={0} max={1440} suffix="мин" />
              </Row>
              <Row label="«Снова на связи» после">
                <Num value={form.node_offline_confirm_polls} onChange={(v) => set('node_offline_confirm_polls', v)} min={1} max={60} suffix="опросов" />
              </Row>
              <Row label="Добавлять адреса нод в «Домены»" hint="новые ноды появятся и сразу проверятся">
                <Switch checked={form.auto_import_nodes} onChange={(v) => set('auto_import_nodes', v)} />
              </Row>
            </Section>

            <Section title="Трафик встал">
              <Row label="Если за" hint="0 — не следить">
                <Num value={form.no_traffic_minutes} onChange={(v) => set('no_traffic_minutes', v)} min={0} max={60} suffix="мин" />
              </Row>
              <Row label="прошло меньше" hint="проверка IP сразу, без ожидания">
                <Num value={form.no_traffic_mb} onChange={(v) => set('no_traffic_mb', v)} min={0} max={10000} suffix="МБ" />
              </Row>
            </Section>

            <Section title="IP и автосмена">
              <Row label="Автосмена IP" hint="при бане менять A-запись на живой IP">
                <Switch checked={form.auto_switch_enabled} onChange={(v) => set('auto_switch_enabled', v)} />
              </Row>
              <Row label="Пауза после «не в бане»" hint="после бана и смены — без паузы">
                <Num value={form.investigation_cooldown_minutes} onChange={(v) => set('investigation_cooldown_minutes', v)} min={0} max={10080} suffix="мин" />
              </Row>
              <Row label="Сверять A-записи с DNS" hint="увидит IP, сменённый у хостера">
                <Num value={form.dns_refresh_minutes} onChange={(v) => set('dns_refresh_minutes', v)} min={1} max={1440} suffix="мин" />
              </Row>
            </Section>

            <Section title="Система">
              <Row label="Хранить события">
                <Num value={form.events_retention_days} onChange={(v) => set('events_retention_days', v)} min={1} max={3650} suffix="дней" />
              </Row>
              <Row label="Часовой пояс">
                <span className="srow__value">{status?.timezone || '—'}</span>
              </Row>
              <Row label="Пароль входа">
                <span className="srow__value mono">.env → APP_PASSWORD</span>
              </Row>
            </Section>
          </div>
          <Section
            id="traffic"
            title="Трафик пользователей"
            className="sset--solo"
            actions={
              <Link to="/traffic" className="btn btn--sm btn--ghost">
                Открыть
              </Link>
            }
          >
            <Row label="Следить за трафиком" hint="выключено — Cheker не опрашивает пользователей и не шлёт уведомления">
              <Switch checked={form.traffic_enabled} onChange={(v) => set('traffic_enabled', v)} label="Следить за трафиком" />
            </Row>
            {form.traffic_enabled && (
              <div className="srules">
                <Row label="Снимать счётчики каждые">
                  <Num value={form.traffic_poll_minutes} onChange={(v) => set('traffic_poll_minutes', v)} min={1} max={60} suffix="мин" />
                </Row>
                <Row label="Новый пользователь" hint="создан меньше N дней назад и сразу много качает">
                  <span className="srow__pair">
                    <Num value={form.traffic_new_days} onChange={(v) => set('traffic_new_days', v)} min={0} max={365} suffix="дн" />
                    <Num value={form.traffic_new_day_gb} onChange={(v) => set('traffic_new_day_gb', v)} min={0} step={1} suffix="ГБ/сут" />
                  </span>
                </Row>
                <Row label="Долгая закачка" hint="средняя скорость выше порога N опросов подряд — похоже на торрент">
                  <span className="srow__pair">
                    <Num value={form.traffic_rate_mbps} onChange={(v) => set('traffic_rate_mbps', v)} min={0} suffix="Мбит/с" />
                    <Num value={form.traffic_rate_polls} onChange={(v) => set('traffic_rate_polls', v)} min={1} max={60} suffix="опр." />
                  </span>
                </Row>
                <Row label="Много за час">
                  <Num value={form.traffic_hour_gb} onChange={(v) => set('traffic_hour_gb', v)} min={0} suffix="ГБ" />
                </Row>
                <Row label="Много за сутки">
                  <Num value={form.traffic_day_gb} onChange={(v) => set('traffic_day_gb', v)} min={0} suffix="ГБ" />
                </Row>
                <Row label="Резкий рост" hint="за сутки во столько раз больше обычного, но не меньше N ГБ">
                  <span className="srow__pair">
                    <Num value={form.traffic_spike_factor} onChange={(v) => set('traffic_spike_factor', v)} min={0} step={0.5} suffix="раз" />
                    <Num value={form.traffic_spike_min_gb} onChange={(v) => set('traffic_spike_min_gb', v)} min={0} suffix="ГБ" />
                  </span>
                </Row>
                <Row label="Повторять не чаще" hint="раньше — только если расход за сутки вырос вдвое">
                  <Num value={form.traffic_cooldown_hours} onChange={(v) => set('traffic_cooldown_hours', v)} min={1} max={720} suffix="ч" />
                </Row>
                <Row label="Топ в ежедневном отчёте" hint="0 — не показывать">
                  <Num value={form.traffic_summary_top} onChange={(v) => set('traffic_summary_top', v)} min={0} max={50} suffix="польз." />
                </Row>
                <p className="srules__hint">
                  Порог 0 выключает отдельное правило. Обычный расход — медиана за 14 дней, поэтому «резкий рост»
                  начинает работать через 3 дня после включения. Пользователя, которому много качать можно, отметьте
                  «Не следить» на странице «Трафик».
                </p>
              </div>
            )}
          </Section>
        </>
      )}

      {tab === 'sources' && (
        <div className="sgrid">
          <Section title="Общие">
            <Row label="Порт для проверки" hint="у домена можно задать свой">
              <Num value={form.tcp_check_port} onChange={(v) => set('tcp_check_port', v)} min={1} max={65535} width={84} />
            </Row>
            <Row label="Пауза между проверками IP" hint="защита от лимитов сервисов">
              <Num value={form.checker_delay_ms} onChange={(v) => set('checker_delay_ms', v)} min={0} max={60000} suffix="мс" />
            </Row>
          </Section>

          {meta.checkers.map((c) => {
            const observation = !!c.observation_only;
            const enabled = observation || form.enabled_checkers.includes(c.name);
            const Extra = SOURCE_SETTINGS[c.name];
            const st = checkerStatus[c.name];
            const bad = st && /^(Ошибка|Ключ не задан|Токен не задан|Не удалось|URL не задан|Локации не заданы)/.test(st);
            return (
              <section key={c.name} className={`card sset source ${enabled ? 'is-on' : ''}`}>
                <div className="sset__head">
                  <h2 className="sset__title">{c.title}</h2>
                  {observation && <span className="tag tag--muted">только наблюдение</span>}
                  <Switch
                    checked={enabled}
                    disabled={observation}
                    onChange={(v) => toggleChecker(c.name, v)}
                    label={c.title}
                  />
                </div>
                {c.description && <p className="source__desc">{c.description}</p>}
                {enabled && st && <p className={`source__status ${bad ? 'is-bad' : ''}`}>{st}</p>}
                {enabled && Extra && (
                  <div className="sset__body">
                    <Extra form={form} set={set} />
                  </div>
                )}
              </section>
            );
          })}
        </div>
      )}

      {tab === 'notify' && (
        <div className="sgrid">
          <Section
            title="Уведомления в Telegram"
            className="sset--span"
            actions={
              <button type="button" className="btn btn--sm btn--ghost" disabled={!!testing} onClick={() => test('telegram')}>
                {testing === 'telegram' ? <Spinner size={16} /> : <IconSend size={16} />}
                <span>Тест</span>
              </button>
            }
          >
            <div className="notify-groups">
              {[
                ...NOTIFY_GROUPS,
                {
                  title: 'Другое',
                  keys: Object.keys(meta.eventTypes).filter((k) => !NOTIFY_GROUPS.some((g) => g.keys.includes(k))),
                },
              ]
                .map((g) => ({ ...g, keys: g.keys.filter((k) => k in meta.eventTypes) }))
                .filter((g) => g.keys.length)
                .map((g) => (
                  <div key={g.title} className="notify-group">
                    <span className="notify-group__title">{g.title}</span>
                    {g.keys.map((key) => (
                      <label key={key} className="notify-item">
                        <span>{meta.eventTypes[key]}</span>
                        <Switch
                          checked={form.notify[key]}
                          onChange={(v) => set('notify', { ...form.notify, [key]: v })}
                          label={meta.eventTypes[key]}
                        />
                      </label>
                    ))}
                  </div>
                ))}
            </div>
          </Section>

          <Section
            title="Ежедневный отчёт"
            className="sset--span sset--inline"
            actions={
              <button type="button" className="btn btn--sm btn--ghost" disabled={!!testing} onClick={() => test('summary')}>
                {testing === 'summary' ? <Spinner size={16} /> : <IconSend size={16} />}
                <span>Отправить сейчас</span>
              </button>
            }
          >
            <Row label="Отправлять отчёт" hint="IP в бане и живые по каждой ноде, замены за сутки">
              <Switch checked={form.daily_summary_enabled} onChange={(v) => set('daily_summary_enabled', v)} />
            </Row>
            <Row label="Время" hint={status?.timezone}>
              <input
                className="snum__input snum__input--time"
                type="time"
                value={form.daily_summary_time}
                onChange={(e) => set('daily_summary_time', e.target.value)}
              />
            </Row>
          </Section>
        </div>
      )}

      <div className={`savebar ${dirty ? 'is-visible' : ''}`}>
        <span>Есть несохранённые изменения</span>
        <div className="savebar__actions">
          <button type="button" className="btn btn--ghost" onClick={() => setForm(saved)} disabled={saving}>
            Сбросить
          </button>
          <button type="button" className="btn btn--primary" onClick={save} disabled={saving}>
            {saving ? 'Сохраняю…' : 'Сохранить'}
          </button>
        </div>
      </div>
    </div>
  );
}
