import { useState } from 'react';
import { KeyboardAvoidingView, Platform, StyleSheet } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { ThemedText } from '@/components/themed-text';
import { ThemedView } from '@/components/themed-view';
import { Button, ErrorText, Field } from '@/components/ui';
import { SCREEN_GLOW } from '@/components/screen';
import { Colors, Spacing } from '@/constants/theme';
import { ApiError } from '@/lib/api';
import { useAuth } from '@/lib/auth';

export default function LoginScreen() {
  const { signIn } = useAuth();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [otp, setOtp] = useState('');
  const [needOtp, setNeedOtp] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setLoading(true);
    setError(null);
    try {
      await signIn(email.trim(), password, needOtp ? otp : undefined);
    } catch (e) {
      if (e instanceof ApiError && e.code === 'AUTH401_2') {
        setNeedOtp(true);
        setError(otp ? e.message : '인증 앱의 6자리 코드를 입력해 주세요.');
      } else {
        setError(e instanceof Error ? e.message : String(e));
      }
    } finally {
      setLoading(false);
    }
  };

  return (
    <ThemedView style={styles.root}>
      <SafeAreaView style={styles.safe}>
        <KeyboardAvoidingView
          behavior={Platform.OS === 'ios' ? 'padding' : undefined}
          style={styles.form}>
          <ThemedText type="title" style={{ color: Colors.dark.accentText }}>
            Stock-olm
          </ThemedText>
          <ThemedText type="small" themeColor="textSecondary">
            서버에 등록한 관리자 계정으로 로그인합니다.
          </ThemedText>
          <Field
            placeholder="이메일"
            autoCapitalize="none"
            autoComplete="email"
            keyboardType="email-address"
            value={email}
            onChangeText={setEmail}
          />
          <Field
            placeholder="비밀번호"
            secureTextEntry
            autoComplete="password"
            value={password}
            onChangeText={setPassword}
          />
          {needOtp && (
            <Field
              placeholder="2단계 인증 코드 (6자리)"
              keyboardType="number-pad"
              autoComplete="one-time-code"
              maxLength={6}
              value={otp}
              onChangeText={setOtp}
            />
          )}
          <ErrorText message={error} />
          <Button
            title="로그인"
            onPress={submit}
            loading={loading}
            disabled={!email || !password}
          />
        </KeyboardAvoidingView>
      </SafeAreaView>
    </ThemedView>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundImage: SCREEN_GLOW },
  safe: { flex: 1, justifyContent: 'center', alignItems: 'center' },
  form: { width: '100%', maxWidth: 420, padding: Spacing.four, gap: Spacing.three },
});
