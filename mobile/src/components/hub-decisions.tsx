import { useState } from 'react';
import { Pressable, StyleSheet, View } from 'react-native';

import { ThemedText } from '@/components/themed-text';
import { Card, SideBadge } from '@/components/ui';
import { Spacing } from '@/constants/theme';
import type { HubDecision, HubSummary, PopularStock } from '@/lib/api';

const ACTION_ORDER = { BUY: 0, SELL: 1, HOLD: 2 };

function shortDate(day: string) {
  const [, month, date] = day.split('-');
  return `${Number(month)}월 ${Number(date)}일`;
}

/** The hub's decisions on its latest day. Tap one for what it was based on. */
export function HubDecisions({
  decisions,
  summary,
}: {
  decisions: HubDecision[];
  summary: HubSummary | null;
}) {
  const day = decisions[0]?.decision_date;
  if (!day) return null;
  const today = decisions
    .filter((decision) => decision.decision_date === day)
    .sort((a, b) => ACTION_ORDER[a.action] - ACTION_ORDER[b.action]);
  // Most popular stocks end in 유지; keep them out of the way of the user's own.
  const isExtra = (decision: HubDecision) => !!decision.popular && decision.action === 'HOLD';
  const extra = today.filter(isExtra);
  return (
    <Card>
      <ThemedText type="smallBold">허브 판단 · {shortDate(day)}</ThemedText>
      {summary?.date === day && <ThemedText>{summary.text}</ThemedText>}
      <ThemedText type="small" themeColor="textSecondary">
        AI가 네 가지 분석을 모아 정한 결과입니다. 매수와 매도는 주문 탭에서 승인해야 주문됩니다.
      </ThemedText>
      {today
        .filter((decision) => !isExtra(decision))
        .map((decision) => (
          <DecisionRow key={decision.id} decision={decision} />
        ))}
      {extra.length > 0 && (
        <Expandable title={`인기 종목 중 유지 ${extra.length}개`}>
          {extra.map((decision) => (
            <DecisionRow key={decision.id} decision={decision} />
          ))}
        </Expandable>
      )}
    </Card>
  );
}

/** The popular stocks picked on the last trading day, and why. */
export function PopularStocks({ stocks }: { stocks: PopularStock[] }) {
  if (stocks.length === 0) return null;
  return (
    <Card>
      <Expandable title={`인기 종목 ${stocks.length}개 · ${shortDate(stocks[0].pick_date)}`}>
        <ThemedText type="small" themeColor="textSecondary">
          {shortDate(stocks[0].basis_date)}에 거래가 많았거나 사람들이 많이 찾아본 종목입니다. 5거래일 동안 내
          종목과 함께 분석합니다.
        </ThemedText>
        {stocks.map((stock) => (
          <View key={stock.symbol} style={styles.pick}>
            <ThemedText type="small" style={{ flex: 1 }}>
              {stock.name}
            </ThemedText>
            <ThemedText type="small" themeColor="textSecondary">
              {stock.sources.join(' · ')}
            </ThemedText>
          </View>
        ))}
      </Expandable>
    </Card>
  );
}

function Expandable({ title, children }: { title: string; children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Pressable
        accessibilityRole="button"
        accessibilityState={{ expanded: open }}
        onPress={() => setOpen(!open)}
        style={styles.row}>
        <ThemedText type="smallBold" style={{ flex: 1 }}>
          {title}
        </ThemedText>
        <ThemedText type="small" themeColor="textSecondary">
          {open ? '접기 ▴' : '보기 ▾'}
        </ThemedText>
      </Pressable>
      {open && children}
    </>
  );
}

function DecisionRow({ decision }: { decision: HubDecision }) {
  const [open, setOpen] = useState(false);
  const hasEvidence = decision.evidence.length > 0;
  return (
    <View style={styles.block}>
      <Pressable
        accessibilityRole="button"
        accessibilityState={{ expanded: open }}
        disabled={!hasEvidence}
        onPress={() => setOpen(!open)}
        style={styles.row}>
        <SideBadge side={decision.action} />
        <ThemedText type="smallBold" style={{ flex: 1 }}>
          {decision.name ?? decision.symbol}
          {decision.popular && (
            <ThemedText type="small" themeColor="textSecondary">
              {'  '}인기 종목
            </ThemedText>
          )}
        </ThemedText>
        {hasEvidence && (
          <ThemedText type="small" themeColor="textSecondary">
            근거 {open ? '▴' : '▾'}
          </ThemedText>
        )}
      </Pressable>
      <ThemedText type="small">{decision.summary}</ThemedText>
      {decision.note && (
        <ThemedText type="small" themeColor="warn">
          {decision.note}
        </ThemedText>
      )}
      {open &&
        decision.evidence.map((item, index) => (
          <ThemedText key={index} type="small" themeColor="textSecondary">
            {item.agent} · {item.text}
          </ThemedText>
        ))}
    </View>
  );
}

const styles = StyleSheet.create({
  block: { gap: Spacing.one },
  row: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two, minHeight: 44 },
  pick: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two },
});
