import { StyleSheet, View } from 'react-native';

import { ThemedText } from '@/components/themed-text';
import { Card, Divider, formatNumber } from '@/components/ui';
import { Spacing } from '@/constants/theme';
import type { Scorecard, WeeklyReport } from '@/lib/api';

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
      {report.scorecard && <ScorecardSection scorecard={report.scorecard} />}
    </Card>
  );
}

function rate(value: number) {
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}%`;
}

function score({ right, total }: { right: number; total: number }) {
  return total === 0 ? '아직 없음' : `${total}번 중 ${right}번 맞음`;
}

/** Were the hub and the agents right? Shown only; nothing is decided from it. */
function ScorecardSection({ scorecard }: { scorecard: Scorecard }) {
  const { agents, hub, virtual } = scorecard;
  const few = [...agents, hub.trades].some((item) => !item.enough);
  return (
    <>
      <Divider />
      <ThemedText type="smallBold">
        성적표 · {shortDate(scorecard.since)}~{shortDate(scorecard.as_of)}
      </ThemedText>
      <ThemedText type="small" themeColor="textMuted">
        같은 돈으로 따라 했다면 (가상)
      </ThemedText>
      <Row label={`허브대로 (${virtual.hub.buys}번 삼)`} value={rate(virtual.hub.return_rate)} />
      <Row
        label={`차트 신호만 (${virtual.technical.buys}번 삼)`}
        value={rate(virtual.technical.return_rate)}
      />
      <Row label="코스피" value={rate(virtual.kospi)} />
      <ThemedText type="small" themeColor="textMuted">
        의견이 맞았는지 (코스피와 비교)
      </ThemedText>
      <Row label={`허브 매수·매도 · ${hub.days}거래일 뒤`} value={score(hub.trades)} />
      <Row
        label={`허브 유지 · ${hub.days}거래일 뒤`}
        value={
          hub.holds.total === 0 ? '아직 없음' : `${hub.holds.total}번 중 ${hub.holds.missed}번 놓침`
        }
      />
      {agents.map((item) => (
        <Row
          key={`${item.agent}-${item.days}`}
          label={`${item.label} · ${item.days}거래일 뒤`}
          value={score(item)}
        />
      ))}
      <ThemedText type="small" themeColor="textMuted">
        {few ? '20번이 안 되는 점수는 우연일 수 있어 참고만 하세요. ' : ''}
        &apos;놓침&apos;은 유지한 뒤 코스피보다 5%p 넘게 오른 종목(가지고 있었다면 내린 종목)입니다.
        중립 의견은 채점하지 않습니다.
        {scorecard.without_price > 0
          ? ` 시세를 못 가져온 ${scorecard.without_price}종목은 뺐습니다.`
          : ''}
      </ThemedText>
    </>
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
