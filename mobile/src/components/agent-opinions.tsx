import { useState } from 'react';
import { Linking, Pressable, StyleSheet, View } from 'react-native';

import { ThemedText } from '@/components/themed-text';
import { Divider } from '@/components/ui';
import { Spacing, type ThemeColor } from '@/constants/theme';
import type { AgentOpinion } from '@/lib/api';

const VERDICT_COLOR: Record<AgentOpinion['verdict'], ThemeColor> = {
  POSITIVE: 'ok',
  NEUTRAL: 'textMuted',
  NEGATIVE: 'warn',
};

/** Analysis agents' reference opinions under a signal or order. Tap for the reasons. */
export function AgentOpinions({ opinions }: { opinions?: AgentOpinion[] }) {
  if (!opinions?.length) return null;
  return (
    <>
      <Divider />
      {opinions.map((opinion) => (
        <OpinionRow key={opinion.agent} opinion={opinion} />
      ))}
    </>
  );
}

function OpinionRow({ opinion }: { opinion: AgentOpinion }) {
  const [open, setOpen] = useState(false);
  const url = opinion.reasons.find((reason) => reason.url)?.url;
  return (
    <View style={styles.block}>
      <Pressable
        accessibilityRole="button"
        accessibilityState={{ expanded: open }}
        onPress={() => setOpen(!open)}
        style={styles.row}>
        <ThemedText type="small" themeColor="textSecondary" style={{ flex: 1 }}>
          {opinion.agent_label} 의견 (참고)
        </ThemedText>
        <ThemedText type="smallBold" themeColor={VERDICT_COLOR[opinion.verdict]}>
          {opinion.verdict_label} {open ? '▴' : '▾'}
        </ThemedText>
      </Pressable>
      {open && (
        <>
          <ThemedText type="small">{opinion.explanation}</ThemedText>
          {url && (
            <Pressable
              accessibilityRole="link"
              onPress={() => void Linking.openURL(url)}
              style={styles.row}>
              <ThemedText type="small" themeColor="accentText">
                원문 보기
              </ThemedText>
            </Pressable>
          )}
        </>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  block: { gap: Spacing.one },
  row: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two, minHeight: 44 },
});
