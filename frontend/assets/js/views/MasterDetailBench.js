(function () {
  const STATUS_LABEL = {
    queued: "待排缸",
    dyeing: "染色中",
    dyed: "染毕",
    wound: "已络筒",
    finished: "成品",
    shipped: "已出库",
  };

  window.MasterDetailBench = {
    data() {
      return {
        lots: [],
        selectedId: null,
        detail: null,
        timeline: [],
        mount: null,
        upper: 1000,
        lower: 1000,
        search: "",
        err: "",
        msg: "",
        loading: false,
      };
    },
    computed: {
      filteredLots() {
        const q = this.search.trim().toLowerCase();
        if (!q) return this.lots;
        return this.lots.filter(
          (l) =>
            l.lot_code.toLowerCase().includes(q) ||
            (l.color_name && l.color_name.toLowerCase().includes(q))
        );
      },
    },
    methods: {
      statusText(s) {
        return STATUS_LABEL[s] || s;
      },
      async refreshList() {
        this.loading = true;
        this.err = "";
        try {
          const res = await YarnApi.listCones();
          this.lots = res.items || [];
          if (!this.selectedId && this.lots.length) {
            await this.selectLot(this.lots[0].id);
          }
        } catch (e) {
          this.err = e.message;
        } finally {
          this.loading = false;
        }
      },
      async selectLot(id) {
        this.selectedId = id;
        this.msg = "";
        try {
          const [d, t, m] = await Promise.all([
            YarnApi.getCone(id),
            YarnApi.getTimeline(id),
            YarnApi.getMount(id),
          ]);
          this.detail = d;
          this.mount = m;
          this.timeline = (t.events || []).slice().reverse();
        } catch (e) {
          this.err = e.message;
        }
      },
      async mountNow() {
        this.err = "";
        this.msg = "";
        if (!this.selectedId) return;
        try {
          await YarnApi.wind(this.selectedId, this.upper, this.lower);
          this.msg = "已正式上机入米数册";
        } catch (e) {
          this.err = e.message;
        }
        await this.selectLot(this.selectedId);
      },
      async bookShadow() {
        this.err = "";
        this.msg = "";
        if (!this.selectedId) return;
        try {
          await YarnApi.bookShadow(this.selectedId, this.upper, this.lower);
          this.msg = "已记入影子待复测簿，上机栏保持零改";
        } catch (e) {
          this.err = e.message;
        }
        await this.selectLot(this.selectedId);
      },
      async promoteShadow() {
        this.err = "";
        this.msg = "";
        if (!this.selectedId) return;
        try {
          await YarnApi.promoteShadow(this.selectedId);
          this.msg = "复测合格，影账已原子升正";
        } catch (e) {
          this.err = e.message;
        }
        await this.selectLot(this.selectedId);
      },
      moistureClass(pct) {
        return pct > 7.5 ? "badge badge-warn" : "badge";
      },
    },
    mounted() {
      this.refreshList();
    },
    template: `
      <div class="master-detail">
        <section class="panel">
          <div class="panel-head">纱批列表</div>
          <div style="padding:10px 12px;border-bottom:1px solid var(--cream-200)">
            <input v-model="search" placeholder="批号 / 色号" style="width:100%;padding:8px;border-radius:8px;border:1px solid var(--cream-200)" />
          </div>
          <ul class="lot-list">
            <li v-for="lot in filteredLots" :key="lot.id"
                :class="{ selected: lot.id === selectedId }"
                @click="selectLot(lot.id)">
              <div class="lot-code">{{ lot.lot_code }}</div>
              <div class="lot-meta">{{ lot.color_name }} · {{ statusText(lot.status) }}</div>
            </li>
          </ul>
        </section>
        <section class="panel" v-if="detail">
          <div class="panel-head">批详情与染程时间线</div>
          <div class="detail-grid">
            <div class="detail-card">
              <h3>{{ detail.lot.lot_code }} — {{ detail.lot.color_name }}</h3>
              <div class="kv">
                <span class="k">混纺</span><span>{{ detail.lot.fiber_blend }}</span>
                <span class="k">状态</span><span>{{ statusText(detail.lot.status) }}</span>
                <span class="k">目标捻度</span><span>{{ detail.lot.target_twist_cpm }} cpm</span>
                <span class="k">含水</span>
                <span><span :class="moistureClass(detail.lot.moisture_pct)">{{ detail.lot.moisture_pct }}%</span></span>
                <span class="k">染缸</span><span>{{ detail.lot.vat_code || '—' }}</span>
                <span class="k">络筒闸门</span>
                <span>{{ detail.winding_gate.allowed ? '可上络筒' : detail.winding_gate.reason }}</span>
              </div>
              <div class="mount-bar" v-if="mount">
                <span class="k">上机栏</span>
                <span :class="mount.mount_allowed ? 'badge' : 'badge badge-warn'">
                  {{ mount.mount_allowed ? '可上机' : '零改（禁上）' }}
                </span>
                <span style="margin-left:8px">{{ mount.reason }}</span>
              </div>
              <div class="mount-actions" v-if="mount">
                <template v-if="mount.mount_allowed">
                  <button class="btn btn-primary" @click="mountNow">上络筒</button>
                </template>
                <template v-else>
                  <button class="btn btn-primary" disabled>上络筒</button>
                  <button class="btn" @click="bookShadow">记影子待复测</button>
                  <button class="btn" style="background:var(--cream-200)"
                          :disabled="!mount.shadow_retest_pending" @click="promoteShadow">
                    影账升正
                  </button>
                </template>
                <span class="err" v-if="err">{{ err }}</span>
                <span style="color:var(--ok)" v-if="msg">{{ msg }}</span>
              </div>
              <p class="err" v-if="err && !mount">{{ err }}</p>
            </div>
            <div>
              <div class="panel-head" style="border-radius:8px 8px 0 0">垂直时间线</div>
              <ol class="timeline" style="padding:16px 16px 16px 32px;max-height:420px;overflow:auto">
                <li v-for="ev in timeline" :key="ev.id">
                  <div class="time">{{ ev.occurred_at }}</div>
                  <div class="title">{{ ev.title }}</div>
                  <div>{{ ev.detail }}</div>
                  <div class="lot-meta">{{ ev.event_kind }} · {{ ev.actor }}</div>
                </li>
              </ol>
            </div>
          </div>
        </section>
        <section class="panel" v-else>
          <div class="panel-head">请选择左侧纱批</div>
        </section>
      </div>
    `,
  };
})();