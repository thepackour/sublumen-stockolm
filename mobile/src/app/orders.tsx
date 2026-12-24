import { useFocusEffect } from 'expo-router';
import { useCallback, useState } from 'react';
import { Alert, StyleSheet, View } from 'react-native';

import { AgentOpinions } from '@/components/agent-opinions';
import { Screen } from '@/components/screen';
import { ThemedText } from '@/components/themed-text';
import { WeeklyReportCard } from '@/components/weekly-report-card';
import { Button, Card, Divider, ErrorText, Field, SideBadge, Toggle, formatNumber } from '@/components/ui';
import { Spacing } from '@/constants/theme';
import { useTheme } from '@/hooks/use-theme';
import { api, type Order, type OrderStatus, type TradingSettings, type WeeklyReport } from '@/lib/api';
import { useToken } from '@/lib/auth';

const STATUS_LABEL: Record<OrderStatus, string> = {
  PROPOSED: '승인 대기',
  APPROVED: '승인됨 · 장 시작 뒤 주문',
  SUBMITTING: '주문 보내는 중',
  SUBMITTED: '주문 접수 · 체결 대기',
  FILLED: '체결 완료',
  PARTIAL: '일부만 체결',
  UNFILLED: '미체결로 마감',
  REJECTED: '거절함',
  EXPIRED: '기한 지남',
  VETOED: '리스크 관리가 막음',
  FAILED: '주문 실패',
  UNKNOWN: '확인 중',
};

function formatTime(value: string | null) {
  if (!value) return '-';
  return new Date(value).toLocaleString('ko-KR', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export default function OrdersScreen() {
  const token = useToken();
  const [orders, setOrders] = useState<Order[]>([]);
  const [settings, setSettings] = useState<TradingSettings | null>(null);
  const [report, setReport] = useState<WeeklyReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [nextOrders, nextSettings, reports] = await Promise.all([
        api.orders(token),
        api.tradingSettings(token),
        // Older servers have no reports yet.
        api.weeklyReports(token, 1).catch(() => []),
      ]);
      setOrders(nextOrders);
      setSettings(nextSettings);
      setReport(reports[0] ?? null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [token]);

  useFocusEffect(
    useCallback(() => {
      void load();
    }, [load]),
  );

  const act = async (order: Order, action: 'approve' | 'reject') => {
    setBusyId(order.id);
    setError(null);
    try {
      if (action === 'approve') await api.approveOrder(token, order.id);
      else await api.rejectOrder(token, order.id);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyId(null);
    }
  };

  const confirmApprove = (order: Order) => {
    const side = order.side === 'BUY' ? '매수' : '매도';
    Alert.alert(
      `${order.name ?? order.symbol} ${order.quantity}주 ${side}`,
      `약 ${formatNumber(order.estimated_amount)}원, 모의투자 계좌입니다.\n승인하면 장 시작(09:00) 뒤 서버가 한 번 더 점검하고 시장가로 주문합니다.`,
      [
        { text: '취소', style: 'cancel' },
        { text: '승인', onPress: () => void act(order, 'approve') },
      ],
    );
  };

  const pending = orders.filter((o) => o.status === 'PROPOSED');
  const active = orders.filter((o) =>
    ['APPROVED', 'SUBMITTING', 'SUBMITTED', 'UNKNOWN'].includes(o.status),
  );
  const done = orders.filter((o) => !pending.includes(o) && !active.includes(o));
  const ordering = settings?.automation_mode !== 'SIGNAL_ONLY';

  return (
    <Screen title="주문" refreshing={loading} onRefresh={load}>
      <ErrorText message={error} />
      {settings && !ordering && (
        <Card>
          <ThemedText type="smallBold">주문이 꺼져 있습니다</ThemedText>
          <ThemedText type="small" themeColor="textSecondary">
            대시보드에서 &apos;승인 후 주문&apos;이나 &apos;자동 주문&apos;을 고르면 허브가 낸 매수·매도를 승인해
            모의투자 계좌로 주문할 수 있습니다.
          </ThemedText>
        </Card>
      )}

      <ThemedText type="smallBold">승인 대기 {pending.length}건</ThemedText>
      {pending.length === 0 && (
        <ThemedText type="small" themeColor="textSecondary">
          기다리는 제안이 없습니다. 제안은 평일 장 마감 뒤(16:10)에 만들어집니다.
        </ThemedText>
      )}
      {pending.map((order) => (
        <OrderCard key={order.id} order={order}>
          <ThemedText type="small" themeColor="textSecondary">
            {formatTime(order.expires_at)}까지 승인하지 않으면 자동으로 취소됩니다.
          </ThemedText>
          <View style={styles.actions}>
            <View style={{ flex: 1 }}>
              <Button
                title="거절"
                tone="plain"
                onPress={() => void act(order, 'reject')}
                disabled={busyId !== null}
              />
            </View>
            <View style={{ flex: 2 }}>
              <Button
                title="승인"
                onPress={() => confirmApprove(order)}
                loading={busyId === order.id}
                disabled={busyId !== null}
              />
            </View>
          </View>
        </OrderCard>
      ))}

      {active.length > 0 && <ThemedText type="smallBold">진행 중</ThemedText>}
      {active.map((order) => (
        <OrderCard key={order.id} order={order}>
          {order.status === 'APPROVED' && (
            <Button
              title={order.is_auto ? '주문 취소' : '승인 취소'}
              tone="plain"
              onPress={() => void act(order, 'reject')}
              disabled={busyId !== null}
            />
          )}
        </OrderCard>
      ))}

      {done.length > 0 && <ThemedText type="smallBold">지난 주문</ThemedText>}
      {done.map((order) => (
        <OrderCard key={order.id} order={order} compact />
      ))}

      {report && <WeeklyReportCard report={report} />}

      {settings && <SafetyCard settings={settings} onSaved={setSettings} />}
      {settings && <LimitsCard settings={settings} onSaved={setSettings} />}
    </Screen>
  );
}

function OrderCard({
  order,
  compact,
  children,
}: {
  order: Order;
  compact?: boolean;
  children?: React.ReactNode;
}) {
  const theme = useTheme();
  const bad = ['VETOED', 'FAILED'].includes(order.status);
  return (
    <Card>
      <View style={styles.header}>
        <SideBadge side={order.side} />
        <ThemedText type="smallBold" style={{ flex: 1 }}>
          {order.is_stop_loss ? '손절 · ' : ''}
          {order.name ?? order.symbol} · {order.quantity}주
        </ThemedText>
        <ThemedText type="small" style={{ color: bad ? theme.bad : theme.textSecondary }}>
          {order.is_auto && order.status === 'APPROVED'
            ? '자동 주문 예정'
            : (STATUS_LABEL[order.status] ?? order.status)}
        </ThemedText>
      </View>
      {order.reason && <ThemedText type={compact ? 'small' : 'default'}>{order.reason}</ThemedText>}
      {order.filled_quantity > 0 && order.average_fill_price != null && (
        <ThemedText type="small" themeColor="textSecondary">
          체결 {order.filled_quantity}주 · 평균 {formatNumber(order.average_fill_price)}원
        </ThemedText>
      )}
      {order.veto_reason && (
        <ThemedText type="small" style={{ color: theme.bad }}>
          {order.veto_reason}
        </ThemedText>
      )}
      {order.error_message && (
        <ThemedText type="small" style={{ color: theme.bad }}>
          {order.error_message}
        </ThemedText>
      )}
      {!compact && order.risk_checks.length > 0 && (
        <>
          <Divider />
          <ThemedText type="small" themeColor="textMuted">
            리스크 점검
          </ThemedText>
          {order.risk_checks.map((check) => (
            <ThemedText
              key={check.name}
              type="small"
              style={{ color: check.passed ? theme.textSecondary : theme.bad }}>
              {check.passed ? '✓' : '✕'} {check.detail}
            </ThemedText>
          ))}
        </>
      )}
      {!compact && <AgentOpinions opinions={order.opinions} />}
      {children}
    </Card>
  );
}

/** Stop-loss and market filter. Older servers do not send these settings. */
function SafetyCard({
  settings,
  onSaved,
}: {
  settings: TradingSettings;
  onSaved: (next: TradingSettings) => void;
}) {
  const token = useToken();
  const current = settings.effective.stop_loss_rate;
  const [rate, setRate] = useState(current == null ? '' : String(Math.round(current * 1000) / 10));
  const [saving, setSaving] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  if (current == null) return null;

  const save = async (body: Parameters<typeof api.updateTradingSettings>[1]) => {
    setSaving(true);
    setNote(null);
    try {
      onSaved(await api.updateTradingSettings(token, body));
      setNote('저장했습니다.');
    } catch (e) {
      setNote(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const saveRate = () => {
    const value = Number(rate.trim() || '0');
    if (!(value >= 0 && value <= 50)) {
      setNote('손절 폭은 0에서 50 사이로 적어 주세요.');
      return;
    }
    void save({ stop_loss_rate: value / 100 });
  };

  return (
    <Card>
      <ThemedText type="smallBold">손절과 시장 필터</ThemedText>
      <ThemedText type="small">산 가격보다 이만큼 떨어지면 팔기 (%, 0이면 끔)</ThemedText>
      <Field value={rate} onChangeText={setRate} keyboardType="decimal-pad" />
      <ThemedText type="small" themeColor="textSecondary">
        평일 장 마감 가격으로 확인하고, 다음 거래일 장이 열리면 모두 팝니다.
      </ThemedText>
      <Button title="손절 폭 저장" onPress={saveRate} loading={saving} />
      <Divider />
      <View style={styles.header}>
        <ThemedText type="small" style={{ flex: 1 }}>
          손절은 승인 없이 팔기
        </ThemedText>
        <Toggle
          accessibilityLabel="손절은 승인 없이 팔기"
          value={settings.automation_mode === 'PAPER_AUTO' || !!settings.stop_loss_auto}
          disabled={saving || settings.automation_mode === 'PAPER_AUTO'}
          onValueChange={(on) => void save({ stop_loss_auto: on })}
        />
      </View>
      <View style={styles.header}>
        <ThemedText type="small" style={{ flex: 1 }}>
          코스피가 200일 평균보다 낮으면 새로 사지 않기
        </ThemedText>
        <Toggle
          accessibilityLabel="코스피가 200일 평균보다 낮으면 새로 사지 않기"
          value={!!settings.market_filter}
          disabled={saving}
          onValueChange={(on) => void save({ market_filter: on })}
        />
      </View>
      {note && (
        <ThemedText type="small" themeColor="textSecondary">
          {note}
        </ThemedText>
      )}
    </Card>
  );
}

function LimitsCard({
  settings,
  onSaved,
}: {
  settings: TradingSettings;
  onSaved: (next: TradingSettings) => void;
}) {
  const token = useToken();
  const effective = settings.effective;
  const [amount, setAmount] = useState(String(effective.max_order_amount));
  const [positions, setPositions] = useState(String(effective.max_positions));
  const [weight, setWeight] = useState(String(Math.round(effective.max_weight_per_symbol * 100)));
  const [loss, setLoss] = useState(effective.max_daily_loss ? String(effective.max_daily_loss) : '');
  const [saving, setSaving] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const save = async () => {
    const num = (text: string) => Number(text.replace(/[^0-9.]/g, ''));
    const values = {
      max_order_amount: num(amount),
      max_positions: Math.round(num(positions)),
      max_weight_per_symbol: num(weight) / 100,
      max_daily_loss: loss.trim() ? num(loss) : null,
    };
    if (!values.max_order_amount || !values.max_positions || !values.max_weight_per_symbol) {
      setNote('숫자를 확인해 주세요.');
      return;
    }
    setSaving(true);
    setNote(null);
    try {
      onSaved(await api.updateTradingSettings(token, values));
      setNote('저장했습니다.');
    } catch (e) {
      setNote(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card>
      <ThemedText type="smallBold">리스크 한도</ThemedText>
      <ThemedText type="small" themeColor="textSecondary">
        제안할 때와 주문 직전에 이 한도를 넘으면 서버가 주문을 막습니다. 파는 주문은 보유 수량만 확인합니다.
      </ThemedText>
      <ThemedText type="small">한 번에 살 최대 금액 (원)</ThemedText>
      <Field value={amount} onChangeText={setAmount} keyboardType="number-pad" />
      <ThemedText type="small">최대 보유 종목 수</ThemedText>
      <Field value={positions} onChangeText={setPositions} keyboardType="number-pad" />
      <ThemedText type="small">한 종목 최대 비중 (총자산의 %)</ThemedText>
      <Field value={weight} onChangeText={setWeight} keyboardType="number-pad" />
      <ThemedText type="small">하루 손실 한도 (원, 비우면 사용 안 함)</ThemedText>
      <Field value={loss} onChangeText={setLoss} keyboardType="number-pad" placeholder="예: 300000" />
      <Button title="한도 저장" onPress={() => void save()} loading={saving} />
      {note && (
        <ThemedText type="small" themeColor="textSecondary">
          {note}
        </ThemedText>
      )}
    </Card>
  );
}

const styles = StyleSheet.create({
  header: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two },
  actions: { flexDirection: 'row', gap: Spacing.two },
});
