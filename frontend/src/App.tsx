// 内部后台入口：登录与角色分流统一由 AdminPortal 负责。
// /buyer 是买家端生产页面，内部后台（客服/运营/主管/测试）走这里。
import { AdminPortal } from "./admin/AdminPortal";

export default function App() {
  return <AdminPortal />;
}
