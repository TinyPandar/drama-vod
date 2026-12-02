// plan/quality-ci：控制台的 ESLint 配置，预设与 create-vue 官方脚手架一致：
// eslint-plugin-vue 的 flat/essential（只查正确性，不管模板排版）+ typescript-eslint 的 recommended（不读类型信息）。
// 检查：npm run lint（--max-warnings 0，有警告也算失败）。vue-tsc --noEmit 仍在 npm run build 里。
import pluginVue from "eslint-plugin-vue";
import { defineConfigWithVueTs, vueTsConfigs } from "@vue/eslint-config-typescript";

export default defineConfigWithVueTs(
  { name: "app/files-to-lint", files: ["**/*.{ts,mts,vue}"] },
  pluginVue.configs["flat/essential"],
  vueTsConfigs.recommended,
  {
    name: "app/baseline",
    rules: {
      // baseline：Icon、Notice 是现有的单词组件名，改名要牵动所有引用；新组件仍须多词命名
      "vue/multi-word-component-names": ["error", { ignores: ["Icon", "Notice"] }],
    },
  },
);
