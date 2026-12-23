import { useState } from 'react';
import { Pressable, StyleSheet, View } from 'react-native';

import { ThemedText } from '@/components/themed-text';
import { Card, SideBadge } from '@/components/ui';
import { Spacing } from '@/constants/theme';
import type { HubDecision } from '@/lib/api';

function shortDate(day: string) {
  const [, month, date] = day.split('-');
  return `${Number(month)}월 ${Number(date)}일`;
}

/** The hub's decisions on its latest day. Tap one for what it was based on. */
export function HubDecisions({ decisions }: { decisions: HubDecision[] }) {
  const day = decisions[0]?.decision_date;
  if (!day) return null;
  return (
    <Card>
      <ThemedText type="smallBold">허브 판단 · {shortDate(day)}</ThemedText>
      <ThemedText type="small" themeColor="textSecondary">
        AI가 네 가지 분석을 모아 정한 결과입니다. 매수와 매도는 주문 탭에서 승인해야 주문됩니다.
      </ThemedText>
      {decisions
        .filter((decision) => decision.decision_date === day)
        .map((decision) => (
          <DecisionRow key={decision.id} decision={decision} />
        ))}
    </Card>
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
          {decision.symbol}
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
});
