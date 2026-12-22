// ESLint 扁平配置（frontend 专用，Node 侧后端不在本目录）
// 说明：eslint-plugin-react-hooks v7 的 recommended 已内置 React Compiler 规则集
// （purity / immutability / set-state-in-effect 等），存量 React 18 代码一次性全开会
// 大量爆红且与运行时不匹配。这里只开经典两条，作为渐进迁移的起点：
//   rules-of-hooks   ：Hooks 调用顺序与条件调用，必须 error
//   exhaustive-deps  ：依赖数组漏项，warn（提醒而不阻断构建）
import js from '@eslint/js';
import globals from 'globals';
import tseslint from 'typescript-eslint';
import reactHooks from 'eslint-plugin-react-hooks';
import reactRefresh from 'eslint-plugin-react-refresh';

export default tseslint.config(
  { ignores: ['dist/**', 'coverage/**', 'node_modules/**'] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ['src/**/*.{ts,tsx}'],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: 'module',
      globals: { ...globals.browser },
    },
    plugins: {
      'react-hooks': reactHooks,
      'react-refresh': reactRefresh,
    },
    rules: {
      'react-hooks/rules-of-hooks': 'error',
      'react-hooks/exhaustive-deps': 'warn',
      'react-refresh/only-export-components': ['warn', { allowConstantExport: true }],
      // 与 tsc 的 noUnusedLocals / noUnusedParameters 对齐，避免两套工具重复报同一件事
      '@typescript-eslint/no-unused-vars': [
        'error',
        { argsIgnorePattern: '^_', varsIgnorePattern: '^_' },
      ],
    },
  },
  {
    files: ['vite.config.ts'],
    languageOptions: { globals: { ...globals.node } },
  },
);
