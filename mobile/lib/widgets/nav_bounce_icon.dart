// SPDX-License-Identifier: MIT
//
// 底栏/侧栏图标选中弹跳：active 变 true 时从 0.80 弹性放大到 1.0（260ms easeOutBack）；
// 系统「减弱动态效果」开启时不做缩放。
import 'package:flutter/material.dart';

class NavBounceIcon extends StatefulWidget {
  const NavBounceIcon({
    super.key,
    required this.icon,
    required this.active,
    this.size,
  });

  final IconData icon;
  final bool active;
  final double? size;

  @override
  State<NavBounceIcon> createState() => _NavBounceIconState();
}

class _NavBounceIconState extends State<NavBounceIcon>
    with SingleTickerProviderStateMixin {
  late final AnimationController _ctl;
  late final Animation<double> _scale;

  @override
  void initState() {
    super.initState();
    _ctl = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 260),
      value: widget.active ? 0.0 : 1.0,
    );
    _scale = Tween<double>(begin: 0.80, end: 1.0).animate(
      CurvedAnimation(parent: _ctl, curve: Curves.easeOutBack),
    );
    if (widget.active) _ctl.forward();
  }

  @override
  void didUpdateWidget(covariant NavBounceIcon oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.active && !oldWidget.active) {
      _ctl.forward(from: 0.0);
    } else if (!widget.active && oldWidget.active) {
      _ctl.value = 1.0;
    }
  }

  @override
  void dispose() {
    _ctl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final Widget icon = Icon(widget.icon, size: widget.size);
    if (MediaQuery.of(context).disableAnimations) return icon;
    return ScaleTransition(scale: _scale, child: icon);
  }
}
