// 최상위 화면 컴포넌트의 표시를 검사한다.
// @doc: knowledge/semantic/design/Desktop.md#7-테스트

import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import App from "../../../../src/desktop/renderer/App.vue";

describe("App", () => {
  it("제목과 엔진 연결 안내를 보여 준다", () => {
    const wrapper = mount(App);

    expect(wrapper.get("h1").text()).toBe("RoboFramework");
    expect(wrapper.get("p").text()).toBe("엔진 연결은 아직 없다.");
  });
});
