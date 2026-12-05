import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { App as AntdApp, ConfigProvider, theme } from "antd";
import zhCN from "antd/locale/zh_CN";
import dayjs from "dayjs";
import "dayjs/locale/zh-cn";
import App from "./App";
import "./index.css";

dayjs.locale("zh-cn");
ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ConfigProvider
      locale={zhCN}
      theme={{
        algorithm: theme.darkAlgorithm,
        token: {
          colorPrimary: "#20d8ff",
          colorInfo: "#20d8ff",
          colorSuccess: "#24dfa5",
          colorWarning: "#ffba61",
          colorError: "#ff6f91",
          colorBgBase: "#030813",
          colorBgLayout: "#030813",
          colorBgContainer: "#071528",
          colorBgElevated: "#0a1a2e",
          colorBorder: "#1b405a",
          colorBorderSecondary: "#102d43",
          colorText: "#daf3ff",
          colorTextSecondary: "#85a4bd",
          colorTextTertiary: "#5f7f98",
          borderRadius: 8,
          controlHeight: 36,
          fontFamily: '"PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif',
        },
        components: {
          Layout: {
            headerBg: "rgba(5, 16, 31, 0.92)",
            siderBg: "#050e1d",
            bodyBg: "#030813",
            triggerBg: "#061426",
            triggerColor: "#8bdff4",
          },
          Menu: {
            darkItemBg: "transparent",
            darkItemColor: "#88a6bd",
            darkItemSelectedBg: "rgba(22, 192, 238, 0.18)",
            darkItemSelectedColor: "#dff9ff",
            darkItemHoverBg: "rgba(32, 216, 255, 0.1)",
          },
          Descriptions: {
            labelBg: "#0a2035",
          },
          Table: {
            headerBg: "#0a1f34",
            headerColor: "#8fb8cf",
            rowHoverBg: "rgba(18, 157, 195, 0.1)",
            borderColor: "#12344b",
          },
          Button: {
            primaryShadow: "none",
            defaultBg: "#0a1d31",
            defaultBorderColor: "#24516c",
            defaultColor: "#bcd8e7",
          },
        },
      }}
    >
      <AntdApp>
        <BrowserRouter>
          <App />
        </BrowserRouter>
      </AntdApp>
    </ConfigProvider>
  </React.StrictMode>,
);
