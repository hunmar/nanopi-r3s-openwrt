'use strict';
'require view';
'require rpc';
'require ui';
'require dom';

var callStatus = rpc.declare({
	object: 'gh_sysupgrade',
	method: 'status'
});

var callCheck = rpc.declare({
	object: 'gh_sysupgrade',
	method: 'check'
});

var callDownload = rpc.declare({
	object: 'gh_sysupgrade',
	method: 'download',
	params: ['url', 'sha256', 'size']
});

var callDownloadStart = rpc.declare({
	object: 'gh_sysupgrade',
	method: 'download_start',
	params: ['url', 'sha256', 'size']
});

var callDownloadStatus = rpc.declare({
	object: 'gh_sysupgrade',
	method: 'download_status'
});

var callFlash = rpc.declare({
	object: 'gh_sysupgrade',
	method: 'flash',
	params: ['keep_settings']
});

function formatBytes(bytes) {
	var num = Number(bytes);
	if (!num || num <= 0)
		return '-';
	if (num >= 1048576)
		return (num / 1048576).toFixed(2) + ' MiB (' + num + ' B)';
	if (num >= 1024)
		return (num / 1024).toFixed(1) + ' KiB (' + num + ' B)';
	return num + ' B';
}

function kvRow(label, valueNode) {
	return E('tr', { 'class': 'tr' }, [
		E('td', { 'class': 'td left', 'style': 'width: 28%; font-weight: 600;' }, label),
		E('td', { 'class': 'td left' }, valueNode != null && valueNode !== '' ? valueNode : '-')
	]);
}

function awaitRouterReconnect() {
	if (typeof ui.awaitReconnect === 'function') {
		ui.awaitReconnect(window.location.host);
		return;
	}

	var poll = function() {
		window.setTimeout(function() {
			window.fetch(window.location.href, { cache: 'no-store' })
				.then(function(res) {
					if (res && (res.ok || res.status === 403 || res.status === 401)) {
						window.location.reload();
					} else {
						poll();
					}
				})
				.catch(function() {
					poll();
				});
		}, 4000);
	};

	window.setTimeout(poll, 15000);
}

return view.extend({
	statusData: null,
	checkData: null,
	keepSettings: true,
	busy: false,

	load: function() {
		return Promise.all([
			callStatus().catch(function(err) {
				return { ok: false, error: err && err.message ? err.message : String(err) };
			}),
			callCheck().catch(function(err) {
				return { ok: false, compatible: false, error: err && err.message ? err.message : String(err) };
			})
		]);
	},

	isSafetyMismatch: function(check) {
		return Boolean(
			check &&
			check.compatible === false &&
			(check.manifest_board_name || check.manifest_rootfs_type || check.image_url)
		);
	},

	renderStatusBadge: function(check) {
		if (!check)
			return E('span', { 'class': 'label' }, _('Not checked'));

		if (this.isSafetyMismatch(check))
			return E('span', { 'class': 'label alert-message danger', 'style': 'padding: 2px 8px;' }, _('Incompatible'));

		if (!check.ok)
			return E('span', { 'class': 'label alert-message warning', 'style': 'padding: 2px 8px;' }, _('Check failed'));

		if (check.update_available)
			return E('span', { 'class': 'label alert-message info', 'style': 'padding: 2px 8px;' }, _('Update available'));

		return E('span', { 'class': 'label alert-message success', 'style': 'padding: 2px 8px;' }, _('Up to date'));
	},

	renderInstalledSection: function(status) {
		var inst = (status && status.installed) ? status.installed : {};
		var stagedText = (status && status.staged)
			? _('Yes (verified SHA256: %s)').format((status.staged_sha256 || '').slice(0, 16) + '...')
			: _('No');

		return E('div', { 'class': 'cbi-section' }, [
			E('h3', {}, _('Installed Firmware')),
			E('table', { 'class': 'table' }, [
				kvRow(_('GitHub Repository'), status && status.repo ? E('code', {}, status.repo) : '-'),
				kvRow(_('Firmware Tag'), inst.firmware_tag ? E('code', {}, inst.firmware_tag) : _('Unknown (stock or pre-pipeline build)')),
				kvRow(_('OpenWrt Version'), inst.openwrt_version || inst.distrib_release || '-'),
				kvRow(_('Build Date'), inst.build_date || '-'),
				kvRow(_('Build Commit'), inst.build_sha ? E('code', {}, inst.build_sha) : '-'),
				kvRow(_('Board Name'), status && status.board_name ? E('code', {}, status.board_name) : '-'),
				kvRow(_('Rootfs Type'), status && status.rootfs_type ? E('code', {}, status.rootfs_type) : '-'),
				kvRow(_('Staged Verified Image'), stagedText)
			])
		]);
	},

	renderLatestSection: function(check) {
		var nodes = [
			E('h3', {}, [
				_('Latest GitHub Release'),
				' ',
				this.renderStatusBadge(check)
			])
		];

		if (check && check.error) {
			nodes.push(E('div', { 'class': 'alert-message danger', 'style': 'margin-bottom: 1em;' }, [
				E('strong', {}, this.isSafetyMismatch(check) ? _('Safety Check Failed: ') : _('Error: ')),
				E('span', {}, check.error)
			]));
		}

		if (check && (check.latest_tag || check.image_name)) {
			var compatText = check.compatible
				? _('Compatible (%s / %s)').format(check.manifest_board_name || '-', check.manifest_rootfs_type || '-')
				: _('Incompatible (manifest: %s / %s)').format(check.manifest_board_name || '-', check.manifest_rootfs_type || '-');

			nodes.push(E('table', { 'class': 'table' }, [
				kvRow(_('Release Tag'), check.latest_tag ? E('code', {}, check.latest_tag) : '-'),
				kvRow(_('OpenWrt Version'), check.openwrt_version || '-'),
				kvRow(_('Build Date'), check.build_date || '-'),
				kvRow(_('Image File'), check.image_name ? E('code', {}, check.image_name) : '-'),
				kvRow(_('Image Size'), formatBytes(check.image_size)),
				kvRow(_('SHA256'), check.image_sha256 ? E('code', { 'style': 'word-break: break-all;' }, check.image_sha256) : '-'),
				kvRow(_('Compatibility'), compatText)
			]));

			if (check.release_notes) {
				nodes.push(E('div', { 'style': 'margin-top: 1em;' }, [
					E('h4', {}, _('Release Notes')),
					E('pre', {
						'style': 'white-space: pre-wrap; max-height: 18em; overflow-y: auto; padding: 0.75em; background: rgba(128,128,128,0.1); border-radius: 4px;'
					}, check.release_notes)
				]));
			}
		}

		return E('div', { 'class': 'cbi-section' }, nodes);
	},

	renderActionsSection: function(check) {
		var self = this;
		var canFlash = Boolean(!this.busy && check && check.ok && check.compatible && check.image_url && check.image_sha256 && check.image_size > 0);

		var keepCheckbox = E('input', {
			'type': 'checkbox',
			'id': 'gh-sysupgrade-keep-settings',
			'checked': this.keepSettings ? 'checked' : null,
			'disabled': this.busy ? 'disabled' : null,
			'change': function(ev) {
				self.keepSettings = Boolean(ev.target.checked);
			}
		});

		var checkBtn = E('button', {
			'type': 'button',
			'class': 'btn cbi-button cbi-button-action',
			'disabled': this.busy ? 'disabled' : null,
			'click': ui.createHandlerFn(this, 'handleCheck')
		}, _('Check for updates'));

		var flashBtn = E('button', {
			'type': 'button',
			'class': 'btn cbi-button cbi-button-negative important',
			'style': 'margin-left: 0.5em;',
			'disabled': canFlash ? null : 'disabled',
			'click': ui.createHandlerFn(this, 'handleConfirmFlash')
		}, _('Download, Verify & Flash'));

		return E('div', { 'class': 'cbi-section' }, [
			E('h3', {}, _('Firmware Upgrade Actions')),
			E('div', { 'style': 'margin: 0.75em 0;' }, [
				E('label', { 'for': 'gh-sysupgrade-keep-settings', 'style': 'cursor: pointer;' }, [
					keepCheckbox,
					' ',
					E('strong', {}, _('Keep settings')),
					' — ',
					_('Preserve current configuration files across sysupgrade (recommended)')
				])
			]),
			E('div', { 'class': 'cbi-page-actions', 'style': 'text-align: left;' }, [
				checkBtn,
				flashBtn
			])
		]);
	},

	refreshContent: function() {
		if (!this.contentContainer)
			return;
		dom.content(this.contentContainer, [
			this.renderInstalledSection(this.statusData),
			this.renderLatestSection(this.checkData),
			this.renderActionsSection(this.checkData)
		]);
	},

	handleCheck: function() {
		var self = this;
		this.busy = true;
		this.refreshContent();

		return Promise.all([
			callStatus().catch(function(err) {
				return { ok: false, error: err && err.message ? err.message : String(err) };
			}),
			callCheck().catch(function(err) {
				return { ok: false, compatible: false, error: err && err.message ? err.message : String(err) };
			})
		]).then(function(results) {
			self.statusData = results[0];
			self.checkData = results[1];
			self.busy = false;
			self.refreshContent();
		});
	},

	handleConfirmFlash: function() {
		var self = this;
		var latest = this.checkData;
		if (!latest || !latest.ok || !latest.compatible)
			return;

		var keep = Boolean(this.keepSettings);

		ui.showModal(_('Confirm Firmware Upgrade'), [
			E('p', {}, _('The router will download the release image, verify its SHA256 checksum and sysupgrade compatibility, and immediately reboot to flash.')),
			E('table', { 'class': 'table' }, [
				kvRow(_('Target Release'), E('code', {}, latest.latest_tag || '-')),
				kvRow(_('Image'), E('code', {}, latest.image_name || '-')),
				kvRow(_('Size'), formatBytes(latest.image_size)),
				kvRow(_('Expected SHA256'), E('code', { 'style': 'word-break: break-all;' }, latest.image_sha256 || '-')),
				kvRow(_('Keep Settings'), keep
					? E('strong', {}, _('Yes (preserve configuration)'))
					: E('strong', { 'style': 'color: #c00;' }, _('No — WARNING: all router settings will be erased!')))
			]),
			E('div', { 'class': 'right', 'style': 'margin-top: 1em;' }, [
				E('button', {
					'type': 'button',
					'class': 'btn',
					'click': ui.hideModal
				}, _('Cancel')),
				' ',
				E('button', {
					'type': 'button',
					'class': 'btn cbi-button cbi-button-negative important',
					'click': function() {
						self.executeDownloadAndFlash(latest, keep);
					}
				}, _('Proceed with Upgrade'))
			])
		]);
	},

	pollDownloadUntilReady: function(progressBody) {
		return new Promise(function(resolve, reject) {
			var poll = function() {
				callDownloadStatus()
					.then(function(st) {
						if (!st) {
							reject(new Error(_('Empty response while checking download status.')));
							return;
						}
						if (st.state === 'ready' && st.verified) {
							resolve(st);
							return;
						}
						if (st.state === 'error' || st.ok === false) {
							reject(new Error(st.error || _('Firmware download or verification failed.')));
							return;
						}
						if (st.state === 'verifying') {
							dom.content(progressBody,
								_('Download complete. Verifying SHA256 checksum and running sysupgrade -T...'));
						} else {
							var pct = (st.expected_size > 0)
								? ' (' + Math.min(100, Math.round((st.downloaded_bytes * 100) / st.expected_size)) + '%)'
								: '';
							dom.content(progressBody,
								_('Downloading firmware image: %s / %s%s... Do not power off the router.')
									.format(formatBytes(st.downloaded_bytes), formatBytes(st.expected_size), pct));
						}
						window.setTimeout(poll, 1500);
					})
					.catch(function(err) {
						reject(err);
					});
			};
			window.setTimeout(poll, 1000);
		});
	},

	executeDownloadAndFlash: function(latest, keepSettings) {
		var self = this;
		this.busy = true;
		this.refreshContent();

		var progressBody = E('p', { 'class': 'spinning' },
			_('Starting firmware download and verification... Do not power off the router.'));
		ui.showModal(_('Upgrading Firmware'), [ progressBody ]);

		return callDownloadStart(latest.image_url, latest.image_sha256, Number(latest.image_size))
			.then(function(startRes) {
				if (!startRes || !startRes.ok || !startRes.started) {
					throw new Error((startRes && startRes.error) ? startRes.error : _('Failed to start firmware download.'));
				}
				return self.pollDownloadUntilReady(progressBody);
			})
			.then(function() {
				dom.content(progressBody,
					_('Image verified successfully (SHA256 & sysupgrade -T passed). Starting sysupgrade...'));
				return callFlash(Boolean(keepSettings));
			})
			.then(function(flashRes) {
				if (!flashRes || !flashRes.ok || !flashRes.started) {
					throw new Error((flashRes && flashRes.error) ? flashRes.error : _('Failed to start sysupgrade.'));
				}
				ui.showModal(_('Flashing Firmware — Rebooting'), [
					E('p', { 'class': 'spinning' },
						_('Sysupgrade has started. The router is flashing the new firmware and will reboot automatically. Waiting for the device to come back online...'))
				]);
				awaitRouterReconnect();
			})
			.catch(function(err) {
				self.busy = false;
				ui.hideModal();
				ui.addNotification(_('Firmware Upgrade Failed'), E('p', {}, err && err.message ? err.message : String(err)), 'danger');
				return callStatus().then(function(st) {
					self.statusData = st;
					self.refreshContent();
				}).catch(function() {
					self.refreshContent();
				});
			});
	},

	render: function(data) {
		this.statusData = data[0];
		this.checkData = data[1];
		if (this.statusData && typeof this.statusData.keep_settings === 'boolean') {
			this.keepSettings = this.statusData.keep_settings;
		}
		this.contentContainer = E('div', {});
		this.refreshContent();

		return E('div', { 'class': 'cbi-map' }, [
			E('h2', {}, _('GitHub Sysupgrade')),
			E('div', { 'class': 'cbi-map-descr' },
				_('Check GitHub Releases directly from the router, verify image integrity (SHA256 + sysupgrade -T), and upgrade with one click.')),
			this.contentContainer
		]);
	},

	handleSaveApply: null,
	handleSave: null,
	handleReset: null
});
