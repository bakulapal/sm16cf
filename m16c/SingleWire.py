#!/usr/bin/env python
# coding=utf-8

#
#    Simple Flasher is a serial line flashing application for Renesas M16C
#    16-bit single-chip microcomputer.
#
#    Copyright (C) 2007  Simon Aittamaa <simait-2@student.ltu.se>.
#
#    This program is free software: you can redistribute it and/or modify
#    it under the terms of the GNU General Public License as published by
#    the Free Software Foundation, either version 3 of the License, or
#    (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU General Public License for more details.
#
#    You should have received a copy of the GNU General Public License
#    along with this program.  If not, see <http://www.gnu.org/licenses/>.
#

"""Single-wire (half-duplex) transport for R8C 'mode 3' serial I/O.

The R8C/2x boot ROM supports two standard serial I/O modes that use the
*same* byte framing and command set (0xff page read, 0x41 page program,
0x20 block erase, 0xa7 erase-all, 0x70 status, 0xf5 id-check, ...):

  * Mode 2 - asynchronous two-wire UART on the UART1 pins (TXD1/RXD1).
             Requires an external oscillator.
  * Mode 3 - asynchronous SINGLE-WIRE half-duplex on the MODE pin, driven
             by the internal oscillator (no external crystal needed).

Only the *transport* differs between the two; the application/protocol
layer in Flasher.py is identical. This wrapper lets the unmodified Flasher
talk mode 3 by sitting between it and a pyserial device.

On a single shared wire, the usual bring-up is to tie the FTDI TXD and RXD
together (TXD through a series resistor so the stronger driver wins during
the turnaround). Every byte the host transmits therefore loops straight
back onto RXD as an *echo* before the target's genuine reply arrives. This
class swallows exactly that echo after each write, so Flasher's read()
calls see only the target's response.

It is a thin proxy: everything it does not override (baudrate, is_open,
setRTS/setDTR, close, ...) is delegated to the wrapped device, so it is a
drop-in replacement for the serial.Serial object Flasher expects.
"""

import sys
import time


class SingleWireException(Exception):
	"""Raised on single-wire transport errors (e.g. missing/garbled echo)."""


class SingleWireDevice:
	"""Half-duplex echo-suppressing proxy around a pyserial device.

	Parameters
	----------
	device : serial.Serial
		The already-opened underlying serial port.
	verify_echo : bool
		If True, check that the bytes read back match the bytes written and
		raise SingleWireException on a mismatch. If False (default), the echo
		is merely consumed; line contention during turnaround can corrupt the
		echo without the command itself failing, so verification is opt-in.
	turnaround : float
		Seconds to pause after consuming the echo, before the caller reads
		the target's reply. Gives the shared line time to settle when the
		host driver releases it and the target takes over. Default 0.0.
	debug : bool
		If True, log every write/echo/read on stderr.
	"""

	def __init__(self, device, verify_echo=False, turnaround=0.0, debug=False):
		self.__device = device
		self.__verify_echo = verify_echo
		self.__turnaround = turnaround
		self.__debug = debug

	# -- transport overrides --------------------------------------------

	def write(self, data):
		"""Write data to the wire and consume the half-duplex echo.

		Returns the number of payload bytes written, matching the pyserial
		contract. The echo is read back and discarded (or verified) here so
		that a subsequent read() returns only the target's response.
		"""

		data = bytes(data)
		n = len(data)

		if self.__debug:
			sys.stderr.write(
					'SingleWire: write %d: %s\n' % (n, data.hex())
					)

		self.__device.write(data)
		# Make sure the whole command is on the wire before we try to read
		# its echo; otherwise the echo read can race ahead of the transmit.
		try:
			self.__device.flush()
		except Exception:
			pass

		echo = self.__read_exact(n)
		if len(echo) != n:
			raise SingleWireException(
					'Single-wire echo timeout: expected %d byte(s), got %d. '
					'Check wiring (TXD/RXD tied), that the target is in boot '
					'mode 3, and the baud rate.' % (n, len(echo))
					)

		if self.__debug:
			sys.stderr.write('SingleWire: echo  %d: %s\n' % (n, echo.hex()))

		if self.__verify_echo and echo != data:
			raise SingleWireException(
					'Single-wire echo mismatch: wrote %s, read %s. '
					'Likely line contention or wrong baud rate.'
					% (data.hex(), echo.hex())
					)

		if self.__turnaround:
			time.sleep(self.__turnaround)

		return n

	def read(self, size=1):
		"""Read size bytes of the target's response from the wire."""

		data = self.__read_exact(size)
		if self.__debug:
			sys.stderr.write(
					'SingleWire: read  %d: %s\n' % (len(data), data.hex())
					)
		return data

	# -- helpers ---------------------------------------------------------

	def __read_exact(self, size):
		"""Read up to size bytes, honouring the device timeout per chunk.

		pyserial's read(size) already blocks for up to the configured
		timeout, but can return short on a timeout. We loop so that a brief
		inter-byte gap on the shared line does not truncate a long (256-byte
		page) transfer, while a genuine stall still terminates via timeout.
		"""

		buf = b''
		while len(buf) < size:
			chunk = self.__device.read(size - len(buf))
			if not chunk:
				# Timed out with nothing more to read.
				break
			buf += chunk
		return buf

	# -- transparent delegation for everything else ----------------------

	def __getattr__(self, name):
		# Only reached for attributes not defined on this proxy, so it never
		# shadows write/read above. Lets Flasher use .baudrate, .is_open,
		# .setRTS, .close, etc. directly on the wrapped device.
		return getattr(self.__device, name)

	def __setattr__(self, name, value):
		# Our own (name-mangled) private attributes live on the proxy; every
		# other assignment is forwarded to the wrapped device so that e.g.
		# Flasher's `device.baudrate = baud` actually reprograms the port.
		if name.startswith('_SingleWireDevice__'):
			object.__setattr__(self, name, value)
		else:
			setattr(self.__device, name, value)
