import { router, useFocusEffect } from 'expo-router';
import { useCallback, useState } from 'react';
import { Alert, StyleSheet, View } from 'react-native';

import { Screen } from '@/components/screen';
import { StrategiesSection } from '@/components/strategies-section';
import { ThemedText } from '@/components/themed-text';
import { Button, Card, Chip, ErrorText, SideBadge, Toggle, formatNumber } from '@/components/ui';
import { Spacing } from '@/constants/theme';
import { api, type Account, type AutomationMode, type Position, type Signal, type TradingStatus } from '@/lib/api';
import { useAuth, useToken } from '@/lib/auth';
import { registerForPush } from '@/lib/push';

const MODES: { mode: AutomationMode; label: string }[] = [
  { mode: 'SIGNAL_ONLY', label: '알림만' },
  { mode: 'APPROVAL', label: '승인 후 주문' },
  { mode: 'PAPER_AUTO', label: '자동 주문' },
];

const MODE_LABEL: Record<string, string> = {
  SIGNAL_ONLY: '1단계 · 신호 알림만 (주문은 직접)',
  APPROVAL: '2단계 · 앱에서 승인하면 주문',
  PAPER_AUTO: '3단계 · 모의투자 자동',
  LIVE_AUTO: '4단계 · 실전 소액 자동',
};

export default function DashboardScreen() {
  const token = useToken();
  const { signOut } = useAuth();
  const [status, setStatus] = useState<TradingStatus | null>(null);
  const [recent, setRecent] = useState<Signal[]>([]);
  const [account, setAccount] = useState<Account | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pushNote, setPushNote] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [nextStatus, signals, nextAccount] = await Promise.all([
        api.status(token),
        api.signals(token, 3),
        // Older servers have no /account yet; the card then says so.
        api.account(token).catch(() => null),
      ]);
      setStatus(nextStatus);
      setRecent(signals);
      setAccount(nextAccount);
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

  const toggleKillSwitch = (on: boolean) => {
    const apply = async () => {
      try {
        await api.setKillSwitch(token, on);
        await load();
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    };
    if (on) {
      Alert.alert('긴급 정지', '신호 계산·알림과 주문을 모두 멈춥니다. 계속할까요?', [
        { text: '취소', style: 'cancel' },
        { text: '정지', style: 'destructive', onPress: () => void apply() },
      ]);
    } else {
      void apply();
    }
  };

  const changeMode = async (mode: AutomationMode) => {
    if (mode === status?.automation_mode) return;
    const apply = async () => {
      try {
        await api.updateTradingSettings(token, { automation_mode: mode });
        await load();
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    };
    if (mode === 'PAPER_AUTO') {
      let limits: string;
      try {
        const { effective } = await api.tradingSettings(token);
        limits =
          `한 번에 최대 ${formatNumber(effective.max_order_amount)}원, 최대 ${effective.max_positions}종목, ` +
          (effective.max_daily_loss
            ? `하루 손실 한도 ${formatNumber(effective.max_daily_loss)}원`
            : '하루 손실 한도 없음');
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
        return;
      }
      Alert.alert(
        '자동 주문 켜기',
        `허브가 낸 주문은 성적을 확인할 때까지 이 모드에서도 승인해야 나갑니다. 허브를 끈 서버에서만 신호대로 자동 주문합니다. 실제 돈은 쓰지 않습니다.\n\n${limits}`,
        [
          { text: '취소', style: 'cancel' },
          { text: '켜기', onPress: () => void apply() },
        ],
      );
    } else if (mode === 'APPROVAL') {
      Alert.alert(
        '승인 매매 켜기',
        '허브가 매수나 매도로 정하면 모의투자 계좌 주문 제안을 받습니다. 승인한 주문만 서버가 점검한 뒤 보냅니다.',
        [
          { text: '취소', style: 'cancel' },
          { text: '켜기', onPress: () => void apply() },
        ],
      );
    } else {
      void apply();
    }
  };

  const confirmResume = () => {
    Alert.alert(
      '자동 매매 다시 시작',
      '증권사 잔고를 맞는 값으로 보고, 여기서부터 다시 비교합니다. 차이가 난 이유를 확인하셨나요?',
      [
        { text: '취소', style: 'cancel' },
        {
          text: '다시 시작',
          onPress: () =>
            void api
              .resumeAuto(token)
              .then(load)
              .catch((e) => setError(e instanceof Error ? e.message : String(e))),
        },
      ],
    );
  };

  const testPush = async () => {
    setPushNote(null);
    const setup = await registerForPush(token);
    if (!setup.ok) {
      setPushNote(setup.reason);
      return;
    }
    try {
      const result = await api.testPush(token);
      setPushNote(result.sent ? '테스트 알림을 보냈습니다.' : '보내지 못했습니다. 서버 로그를 확인해 주세요.');
    } catch (e) {
      setPushNote(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <Screen
      title="대시보드"
      refreshing={loading}
      onRefresh={() => {
        setRefreshKey((k) => k + 1);
        void load();
      }}>
      <ErrorText message={error} />

      <Card>
        <ThemedText type="smallBold">자동매매 상태</ThemedText>
        <ThemedText>{status ? (MODE_LABEL[status.automation_mode] ?? status.automation_mode) : '-'}</ThemedText>
        <ThemedText type="small" themeColor="textSecondary">
          서버 작업(worker): {status ? (status.worker_alive ? '정상' : '응답 없음') : '-'}
        </ThemedText>
        <View style={styles.row}>
          <View style={{ flex: 1 }}>
            <ThemedText type="smallBold" themeColor="bad">
              긴급 정지
            </ThemedText>
            <ThemedText type="small" themeColor="textSecondary">
              켜면 신호 계산·알림과 주문이 모두 멈춥니다.
            </ThemedText>
          </View>
          <Toggle
            value={status?.kill_switch ?? false}
            onValueChange={toggleKillSwitch}
            disabled={!status}
          />
        </View>
        {status && !status.kill_switch && (
          <View style={styles.chips}>
            {MODES.map(({ mode, label }) => (
              <Chip
                key={mode}
                label={label}
                selected={status.automation_mode === mode}
                onPress={() => void changeMode(mode)}
              />
            ))}
          </View>
        )}
        {status?.last_reconciliation && (
          <ThemedText
            type="small"
            themeColor={status.last_reconciliation.ok ? 'textSecondary' : 'bad'}>
            아침 잔고 비교 ({status.last_reconciliation.day}):{' '}
            {status.last_reconciliation.ok ? '일치' : '불일치'}
          </ThemedText>
        )}
      </Card>

      {status?.auto_halted_at && (
        <Card>
          <ThemedText type="smallBold" themeColor="bad">
            자동 매매가 멈췄습니다
          </ThemedText>
          <ThemedText type="small">{status.auto_halt_reason}</ThemedText>
          <ThemedText type="small" themeColor="textSecondary">
            증권사 앱에서 직접 거래했거나 체결 기록이 빠졌을 때 생깁니다. 다시 시작할 때까지 자동 주문은 나가지
            않습니다.
          </ThemedText>
          <Button title="확인하고 다시 시작" tone="soft" onPress={confirmResume} />
        </Card>
      )}

      {(status?.pending_approvals ?? 0) > 0 && (
        <Card>
          <ThemedText type="smallBold">승인을 기다리는 주문 {status?.pending_approvals}건</ThemedText>
          <Button title="주문 탭에서 확인" onPress={() => router.navigate('/orders')} />
        </Card>
      )}

      <Card>
        <ThemedText type="smallBold">모의투자 계좌</ThemedText>
        {!account || !account.connected ? (
          <>
            <ThemedText type="small" themeColor="textSecondary">
              {status?.broker_status === null
                ? '서버 worker에 한국투자증권 앱키가 없습니다. backend/kis.env를 넣고 worker를 다시 만들어 주세요.'
                : '아직 한국투자증권 모의투자 잔고를 받지 못했습니다.'}
            </ThemedText>
            {status?.broker_status && !status.broker_status.ok && (
              <ThemedText type="small" themeColor="bad">
                {status.broker_status.message} ({new Date(status.broker_status.checked_at).toLocaleString('ko-KR')}, 10분마다 다시 시도)
              </ThemedText>
            )}
          </>
        ) : (
          <>
            <ThemedText type="subtitle">{formatNumber(account.total_value)}원</ThemedText>
            <ThemedText type="small" themeColor="textSecondary">
              현금 {formatNumber(account.cash)}원 · 주식 {formatNumber(account.stock_value)}원
            </ThemedText>
            <ThemedText
              type="small"
              themeColor={account.asset_change >= 0 ? 'buy' : 'sell'}>
              오늘 {account.asset_change >= 0 ? '+' : ''}
              {formatNumber(account.asset_change)}원 · 평가손익 {formatNumber(account.profit_loss)}원
            </ThemedText>
            {account.positions.map((p) => (
              <PositionRow key={p.symbol} position={p} />
            ))}
            <ThemedText type="small" themeColor="textMuted">
              {new Date(account.synced_at).toLocaleString('ko-KR')} 기준 (장중 10분마다 갱신)
            </ThemedText>
          </>
        )}
      </Card>

      <Card>
        <ThemedText type="smallBold">최근 신호</ThemedText>
        {recent.length === 0 && (
          <ThemedText type="small" themeColor="textSecondary">
            아직 신호가 없습니다. 아래 전략에서 전략과 종목을 등록하면 평일 장 마감 뒤(16:10)에 계산합니다.
          </ThemedText>
        )}
        {recent.map((signal) => (
          <View key={signal.id} style={styles.row}>
            <SideBadge side={signal.side} />
            <ThemedText style={{ flex: 1 }}>{signal.symbol}</ThemedText>
            <ThemedText type="small" themeColor="textSecondary">
              {signal.signal_date} · {formatNumber(signal.close_price)}
            </ThemedText>
          </View>
        ))}
      </Card>

      {/* Pull-to-refresh remounts the section so it reloads. */}
      <StrategiesSection key={refreshKey} />

      <Button title="테스트 알림 보내기" onPress={testPush} />
      {pushNote && (
        <ThemedText type="small" themeColor="textSecondary">
          {pushNote}
        </ThemedText>
      )}
      <Button title="로그아웃" tone="plain" onPress={() => void signOut()} />
    </Screen>
  );
}

function PositionRow({ position: p }: { position: Position }) {
  const profit = p.profit_loss ?? null;
  const sign = (profit ?? 0) > 0 ? '+' : '';
  return (
    <View style={styles.position}>
      <View style={styles.row}>
        <ThemedText numberOfLines={1} style={{ flex: 1 }}>
          {p.name ?? p.symbol}
        </ThemedText>
        {profit !== null && (
          <ThemedText
            type="smallBold"
            themeColor={profit > 0 ? 'buy' : profit < 0 ? 'sell' : 'textSecondary'}>
            {sign}
            {formatNumber(profit)}원
            {p.profit_rate != null && ` (${sign}${formatNumber(p.profit_rate * 100, 2)}%)`}
          </ThemedText>
        )}
      </View>
      <ThemedText type="small" themeColor="textSecondary">
        {p.quantity}주 · 평균 {formatNumber(p.average_price)}원
        {p.current_price != null && ` · 현재 ${formatNumber(p.current_price)}원`}
      </ThemedText>
    </View>
  );
}

const styles = StyleSheet.create({
  position: { gap: Spacing.half },
  row: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two },
  chips: { flexDirection: 'row', flexWrap: 'wrap', gap: Spacing.two },
});
