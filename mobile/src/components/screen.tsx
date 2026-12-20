import { RefreshControl, ScrollView, StyleSheet, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { ThemedText } from '@/components/themed-text';
import { BottomTabInset, Colors, MaxContentWidth, Spacing } from '@/constants/theme';

/** Warm glow at the top of every screen, like the web dashboard's background. */
export const SCREEN_GLOW =
  'radial-gradient(520px 320px at 10% -8%, rgba(255, 128, 48, 0.26), transparent 70%), ' +
  'radial-gradient(420px 280px at 100% 0%, rgba(255, 186, 72, 0.14), transparent 70%)';

export function Screen({
  title,
  children,
  refreshing,
  onRefresh,
}: {
  title: string;
  children: React.ReactNode;
  refreshing?: boolean;
  onRefresh?: () => void;
}) {
  return (
    <View style={styles.root}>
      <SafeAreaView style={styles.safe} edges={['top', 'left', 'right']}>
        <ScrollView
          contentContainerStyle={styles.content}
          keyboardShouldPersistTaps="handled"
          refreshControl={
            onRefresh ? (
              <RefreshControl
                refreshing={!!refreshing}
                onRefresh={onRefresh}
                tintColor={Colors.dark.accent}
                colors={[Colors.dark.accent]}
                progressBackgroundColor={Colors.dark.backgroundElement}
              />
            ) : undefined
          }>
          <View style={styles.header}>
            <ThemedText type="smallBold" style={styles.brand}>
              Stock-olm
            </ThemedText>
            <ThemedText type="subtitle">{title}</ThemedText>
          </View>
          {children}
        </ScrollView>
      </SafeAreaView>
    </View>
  );
}

const styles = StyleSheet.create({
  root: {
    flex: 1,
    flexDirection: 'row',
    justifyContent: 'center',
    backgroundColor: Colors.dark.background,
    backgroundImage: SCREEN_GLOW,
  },
  safe: { flex: 1, maxWidth: MaxContentWidth },
  content: {
    padding: Spacing.three,
    gap: Spacing.three,
    paddingBottom: BottomTabInset + Spacing.five,
  },
  header: { gap: Spacing.half, paddingHorizontal: Spacing.one, paddingTop: Spacing.two },
  brand: { color: Colors.dark.accentText, letterSpacing: 0.2 },
});
