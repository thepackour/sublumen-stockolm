import { StyleSheet, View } from 'react-native';

import { ThemedText } from '@/components/themed-text';
import { Card, formatNumber } from '@/components/ui';
import { Spacing } from '@/constants/theme';
import type { WeeklyReport } from '@/lib/api';

function shortDate(day: string) {
  const [, month, date] = day.split('-');
  return `${Number(month)}/${Number(date)}`;
}

function signed(value: number) {
  return `${value > 0 ? '+' : ''}${formatNumber(value)}원`;
}

/** Last week's trading in numbers, made by the server every Saturday. */
export function WeeklyReportCard({ report }: { report: WeeklyReport }) {
  const { account } = report;
  const problems = report.failed + report.missed + report.signals_without_order;
  return (
    <Card>
      <ThemedText type="smallBold">
        주간 리포트 · {shortDate(report.week_start)}~{shortDate(report.week_end)}
      </ThemedText>
      {account?.change != null && (
        <Row
          label="총자산 변화"
          value={`${signed(account.change)}${account.change_rate != null ? ` (${account.change_rate}%)` : ''}`}
          tone={account.change >= 0 ? 'buy' : 'sell'}
        />
      )}
      <Row label="판 주식의 손익 (수수료·세금 제외)" value={signed(report.realized_profit)} />
      <Row label="체결" value={`${report.filled}건 / 주문 ${report.orders}건`} />
      <Row label="산 금액" value={`${formatNumber(report.buy_amount)}원`} />
      <Row label="판 금액" value={`${formatNumber(report.sell_amount)}원`} />
      {report.vetoed > 0 && <Row label="리스크 관리가 막음" value={`${report.vetoed}건`} />}
      {report.partial > 0 && <Row label="일부 체결·미체결" value={`${report.partial}건`} />}
      <Row
        label="실패하거나 빠진 주문"
        value={`${problems}건`}
        tone={problems > 0 ? 'bad' : undefined}
      />
      <Row
        label="아침 잔고 비교"
        value={`일치 ${report.checks_ok}일 · 불일치 ${report.checks_mismatch}일`}
        tone={report.checks_mismatch > 0 ? 'bad' : undefined}
      />
      {report.unknown_cost_quantity > 0 && (
        <ThemedText type="small" themeColor="textMuted">
          앱 밖에서 산 {report.unknown_cost_quantity}주는 산 가격을 몰라 손익에서 뺐습니다.
        </ThemedText>
      )}
    </Card>
  );
}

function Row({
  label,
  value,
  tone,
}: {
  label: string;
  value: string;
  tone?: 'buy' | 'sell' | 'bad';
}) {
  return (
    <View style={styles.row}>
      <ThemedText type="small" themeColor="textSecondary" style={{ flex: 1 }}>
        {label}
      </ThemedText>
      <ThemedText type="small" themeColor={tone}>
        {value}
      </ThemedText>
    </View>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two },
});
